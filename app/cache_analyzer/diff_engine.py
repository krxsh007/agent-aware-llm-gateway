"""Redis-backed rolling session store and exact turn-over-turn divergence diffing."""

from __future__ import annotations

import json
import zlib
from dataclasses import asdict
from typing import Any
from uuid import UUID

import redis.asyncio as aioredis
import structlog
from redis.exceptions import RedisError

from app.cache_analyzer.canonicalizer import VOLATILE_MARKER, canonicalize_request
from app.cache_analyzer.patterns import PriorSessionSnapshot, detect_cache_patterns
from app.cache_analyzer.tokenizer import TokenizerAdapter
from app.schemas.internal import CacheAnalysisResult, CacheStatus, CanonicalizationDiff
from app.schemas.openai import ChatCompletionRequest

logger = structlog.get_logger(__name__)


def compute_divergence_offset(prev_tokens: list[int], curr_tokens: list[int]) -> int:
    """Return exact 0-based index of the first differing token."""
    limit = min(len(prev_tokens), len(curr_tokens))
    for i in range(limit):
        if prev_tokens[i] != curr_tokens[i]:
            return i
    return limit


class SessionDiffEngine:
    """Tracks per-session token trajectories in Redis and analyzes cache efficiency."""

    def __init__(
        self,
        tokenizer: TokenizerAdapter,
        redis_client: aioredis.Redis | None = None,
        *,
        block_size: int = 16,
        session_ttl_sec: int = 3600,
        max_stored_tokens: int = 131072,
    ) -> None:
        self._tokenizer = tokenizer
        self._redis = redis_client
        self._block_size = block_size
        self._session_ttl_sec = session_ttl_sec
        self._max_stored_tokens = max_stored_tokens
        self._memory_fallback: dict[str, bytes] = {}

    def _session_key(self, api_key_id: UUID, session_id: str) -> str:
        return f"cache:sess:{api_key_id}:{session_id}"

    async def _load_prior(self, key: str) -> PriorSessionSnapshot | None:
        raw: bytes | str | None = None
        if self._redis is not None:
            try:
                raw = await self._redis.get(key)
            except (RedisError, OSError) as exc:
                logger.warning("cache_session_load_failed", error=str(exc))
                raw = self._memory_fallback.get(key)
        else:
            raw = self._memory_fallback.get(key)

        if not raw:
            return None

        try:
            raw_bytes = raw.encode("utf-8") if isinstance(raw, str) else raw
            data: dict[str, Any] = json.loads(zlib.decompress(raw_bytes).decode("utf-8"))
            return PriorSessionSnapshot(
                turn_index=int(data["turn_index"]),
                prompt_tokens=int(data["prompt_tokens"]),
                token_ids=[int(x) for x in data["token_ids"]],
                system_hash=data.get("system_hash"),
                tool_schema_fingerprint=data.get("tool_schema_fingerprint"),
                sorted_tool_fingerprint=data.get("sorted_tool_fingerprint"),
                message_hashes=[str(x) for x in data.get("message_hashes", [])],
            )
        except Exception as exc:
            logger.warning("cache_session_decode_failed", error=str(exc))
            return None

    async def _save_snapshot(self, key: str, snapshot: PriorSessionSnapshot) -> None:
        capped_snapshot = PriorSessionSnapshot(
            turn_index=snapshot.turn_index,
            prompt_tokens=snapshot.prompt_tokens,
            token_ids=snapshot.token_ids[: self._max_stored_tokens],
            system_hash=snapshot.system_hash,
            tool_schema_fingerprint=snapshot.tool_schema_fingerprint,
            sorted_tool_fingerprint=snapshot.sorted_tool_fingerprint,
            message_hashes=snapshot.message_hashes,
        )
        blob = zlib.compress(json.dumps(asdict(capped_snapshot)).encode("utf-8"), level=1)
        if self._redis is not None:
            try:
                await self._redis.set(key, blob, ex=self._session_ttl_sec)
                return
            except (RedisError, OSError) as exc:
                logger.warning("cache_session_save_failed", error=str(exc))
        self._memory_fallback[key] = blob

    @staticmethod
    def _strip_volatile_markers_for_history_check(
        request: ChatCompletionRequest,
        tokenizer: TokenizerAdapter,
    ) -> list[str]:
        """Hash messages ignoring gateway-appended [Volatile Context] suffixes."""
        hashes: list[str] = []
        import hashlib

        for m in request.messages:
            if isinstance(m.content, str):
                cleaned = m.content.split(f"\n\n{VOLATILE_MARKER}\n")[0]
                if cleaned.startswith(f"{VOLATILE_MARKER}\n"):
                    cleaned = ""
            elif isinstance(m.content, list):
                filtered = [
                    p
                    for p in m.content
                    if not (
                        isinstance(p, dict)
                        and p.get("type") == "text"
                        and isinstance(p.get("text"), str)
                        and p["text"].startswith(f"{VOLATILE_MARKER}\n")
                    )
                ]
                cleaned = json.dumps(filtered, sort_keys=False, separators=(",", ":"))
            else:
                cleaned = ""
            tc_str = (
                json.dumps(
                    [tc.model_dump(exclude_none=True) for tc in m.tool_calls],
                    separators=(",", ":"),
                )
                if m.tool_calls
                else ""
            )
            hashes.append(hashlib.sha256(f"{m.role}:{cleaned}{tc_str}".encode()).hexdigest())
        _ = tokenizer
        return hashes

    async def analyze_and_transform(
        self,
        *,
        request: ChatCompletionRequest,
        api_key_id: UUID,
        session_id: str | None,
        optimize: bool,
    ) -> tuple[ChatCompletionRequest, CacheAnalysisResult]:
        """Run pattern detection, optional canonicalization, tokenization, and diffing."""
        sess_key = self._session_key(api_key_id, session_id) if session_id else None
        prior = await self._load_prior(sess_key) if sess_key else None

        # Detect anti-patterns on the raw request first so callers see what was broken
        raw_tokens = self._tokenizer.analyze_tokens(request)
        raw_msg_hashes = self._strip_volatile_markers_for_history_check(request, self._tokenizer)
        detected = detect_cache_patterns(
            request,
            system_hash=raw_tokens.system_hash,
            tool_schema_fingerprint=raw_tokens.tool_schema_fingerprint,
            sorted_tool_fingerprint=raw_tokens.sorted_tool_fingerprint,
            message_hashes=raw_msg_hashes,
            prior=prior,
        )

        effective_req = request
        canon_diff = CanonicalizationDiff(applied=False)
        effective_tokens = raw_tokens
        if optimize:
            effective_req, canon_diff = canonicalize_request(request)
            if canon_diff.applied:
                effective_tokens = self._tokenizer.analyze_tokens(effective_req)

        prompt_len = len(effective_tokens.token_ids)
        turn_index = (prior.turn_index + 1) if prior is not None else 0

        if prior is None:
            cache_status: CacheStatus = "COLD_SESSION"
            divergence_offset: int | None = None
            estimated_cached = 0
            wasted_prefill = 0
        else:
            divergence_offset = compute_divergence_offset(
                prior.token_ids, effective_tokens.token_ids
            )
            estimated_cached = (divergence_offset // self._block_size) * self._block_size
            wasted_prefill = max(0, prior.prompt_tokens - estimated_cached) if detected else 0

            if prior.prompt_tokens > 0 and estimated_cached >= int(0.75 * prior.prompt_tokens):
                cache_status = "HIT_ESTIMATED"
            elif estimated_cached > 0:
                cache_status = "PARTIAL_HIT"
            else:
                cache_status = "MISS"

        routing_key = (
            effective_tokens.prefix_hash_512
            or effective_tokens.prefix_hash_256
            or session_id
            or (effective_tokens.block_hashes[0] if effective_tokens.block_hashes else "")
        )

        if sess_key is not None:
            effective_msg_hashes = self._strip_volatile_markers_for_history_check(
                effective_req, self._tokenizer
            )
            await self._save_snapshot(
                sess_key,
                PriorSessionSnapshot(
                    turn_index=turn_index,
                    prompt_tokens=prompt_len,
                    token_ids=effective_tokens.token_ids,
                    system_hash=effective_tokens.system_hash,
                    tool_schema_fingerprint=effective_tokens.tool_schema_fingerprint,
                    sorted_tool_fingerprint=effective_tokens.sorted_tool_fingerprint,
                    message_hashes=effective_msg_hashes,
                ),
            )

        result = CacheAnalysisResult(
            session_id=session_id,
            turn_index=turn_index,
            cache_status=cache_status,
            prompt_tokens=prompt_len,
            prefix_hash_256=effective_tokens.prefix_hash_256,
            prefix_hash_512=effective_tokens.prefix_hash_512,
            routing_key=routing_key,
            block_hashes=effective_tokens.block_hashes,
            token_ids=effective_tokens.token_ids,
            divergence_token_offset=divergence_offset,
            estimated_cached_tokens=estimated_cached,
            wasted_prefill_tokens=wasted_prefill,
            detected_patterns=detected,
            canonicalization=canon_diff,
        )
        return effective_req, result
