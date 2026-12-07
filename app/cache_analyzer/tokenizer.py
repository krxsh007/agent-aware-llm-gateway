"""Prompt serializer, tokenizer adapter, and block-aligned SHA-256 prefix hasher."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

import tiktoken
from jinja2.sandbox import SandboxedEnvironment

from app.schemas.openai import ChatCompletionRequest


@dataclass
class TokenizedPrompt:
    """Tokenized prompt with block-aligned hashes and milestone prefix hashes."""

    token_ids: list[int]
    block_hashes: list[str]
    prefix_hash_256: str | None
    prefix_hash_512: str | None
    system_hash: str | None
    tool_schema_fingerprint: str | None
    sorted_tool_fingerprint: str | None
    message_hashes: list[str]


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_ints(token_ids: list[int]) -> str:
    h = hashlib.sha256()
    for tid in token_ids:
        h.update(tid.to_bytes(4, "little", signed=True))
    return h.hexdigest()


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _raw_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=False, separators=(",", ":"), ensure_ascii=False)


class TokenizerAdapter:
    """Caches tokenizers and renders OpenAI payloads to exact token sequences."""

    def __init__(
        self,
        model_tokenizers: dict[str, str] | None = None,
        block_size: int = 16,
    ) -> None:
        self._model_tokenizers = model_tokenizers or {"default": "tiktoken:cl100k_base"}
        self._block_size = block_size
        self._tiktoken_cache: dict[str, tiktoken.Encoding] = {}
        self._hf_cache: dict[str, tuple[Any, Any]] = {}
        self._jinja_env = SandboxedEnvironment()

    def _resolve_spec(self, model: str) -> str:
        if model in self._model_tokenizers:
            return self._model_tokenizers[model]
        for prefix, spec in self._model_tokenizers.items():
            if prefix != "default" and model.startswith(prefix):
                return spec
        return self._model_tokenizers.get("default", "tiktoken:cl100k_base")

    def _get_tiktoken(self, name: str) -> tiktoken.Encoding:
        enc = self._tiktoken_cache.get(name)
        if enc is None:
            enc = tiktoken.get_encoding(name)
            self._tiktoken_cache[name] = enc
        return enc

    def _get_hf_tokenizer(self, repo_or_path: str) -> tuple[Any, Any]:
        cached = self._hf_cache.get(repo_or_path)
        if cached is not None:
            return cached
        from pathlib import Path

        from tokenizers import Tokenizer

        path = Path(repo_or_path)
        if path.is_dir():
            tok = Tokenizer.from_file(str(path / "tokenizer.json"))
            cfg_path = path / "tokenizer_config.json"
            tmpl = None
            if cfg_path.exists():
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                raw_tmpl = cfg.get("chat_template")
                if isinstance(raw_tmpl, str):
                    tmpl = self._jinja_env.from_string(raw_tmpl)
            self._hf_cache[repo_or_path] = (tok, tmpl)
            return tok, tmpl

        tok = Tokenizer.from_pretrained(repo_or_path)
        self._hf_cache[repo_or_path] = (tok, None)
        return tok, None

    def encode(self, text: str, model: str) -> list[int]:
        """Encode rendered prompt text into integer token IDs."""
        spec = self._resolve_spec(model)
        if spec.startswith("hf:"):
            hf_id = spec[3:]
            tok, _ = self._get_hf_tokenizer(hf_id)
            return list(tok.encode(text).ids)
        enc_name = spec[9:] if spec.startswith("tiktoken:") else spec
        return self._get_tiktoken(enc_name).encode(text, disallowed_special=())

    def render_prompt(self, request: ChatCompletionRequest) -> str:
        """Render request into deterministic prompt string preserving key order & whitespace."""
        spec = self._resolve_spec(request.model)
        if spec.startswith("hf:"):
            _, tmpl = self._get_hf_tokenizer(spec[3:])
            if tmpl is not None:
                msgs = [m.model_dump(exclude_none=True) for m in request.messages]
                return str(
                    tmpl.render(
                        messages=msgs,
                        tools=request.tools,
                        add_generation_prompt=True,
                    )
                )

        parts: list[str] = []
        if request.tools:
            parts.append(f"<|tools|>{_raw_json(request.tools)}")
        if request.functions:
            parts.append(f"<|functions|>{_raw_json(request.functions)}")
        for msg in request.messages:
            content = msg.content
            c_str = _raw_json(content) if isinstance(content, list) else content or ""
            tc_str = (
                _raw_json([tc.model_dump(exclude_none=True) for tc in msg.tool_calls])
                if msg.tool_calls
                else ""
            )
            name_str = f":{msg.name}" if msg.name else ""
            parts.append(f"<|{msg.role}{name_str}|>{c_str}{tc_str}")
        return "\n".join(parts)

    def analyze_tokens(self, request: ChatCompletionRequest) -> TokenizedPrompt:
        """Render, tokenize, and compute chained block hashes and milestone hashes."""
        rendered = self.render_prompt(request)
        token_ids = self.encode(rendered, request.model)
        block_hashes = self.compute_block_hashes(token_ids)

        prefix_hash_256 = _sha256_ints(token_ids[:256]) if len(token_ids) >= 256 else None
        prefix_hash_512 = _sha256_ints(token_ids[:512]) if len(token_ids) >= 512 else None

        system_parts = [
            m.content if isinstance(m.content, str) else _raw_json(m.content)
            for m in request.messages
            if m.role in ("system", "developer") and m.content is not None
        ]
        system_hash = _sha256_text("\n".join(system_parts)) if system_parts else None

        tool_payload = request.tools or request.functions
        tool_fp = _sha256_text(_raw_json(tool_payload)) if tool_payload else None
        sorted_tool_fp = (
            _sha256_text(_canonical_json(self._sort_tools(tool_payload))) if tool_payload else None
        )

        msg_hashes = [
            _sha256_text(
                f"{m.role}:"
                + (m.content if isinstance(m.content, str) else _raw_json(m.content or ""))
                + (_raw_json([tc.model_dump(exclude_none=True) for tc in m.tool_calls])
                   if m.tool_calls
                   else "")
            )
            for m in request.messages
        ]

        return TokenizedPrompt(
            token_ids=token_ids,
            block_hashes=block_hashes,
            prefix_hash_256=prefix_hash_256,
            prefix_hash_512=prefix_hash_512,
            system_hash=system_hash,
            tool_schema_fingerprint=tool_fp,
            sorted_tool_fingerprint=sorted_tool_fp,
            message_hashes=msg_hashes,
        )

    def compute_block_hashes(self, token_ids: list[int]) -> list[str]:
        """Compute chained SHA-256 block hashes so early edits invalidate all later blocks."""
        hashes: list[str] = []
        prev = b""
        bs = self._block_size
        for start in range(0, len(token_ids), bs):
            block = token_ids[start : start + bs]
            h = hashlib.sha256(prev)
            for tid in block:
                h.update(tid.to_bytes(4, "little", signed=True))
            digest = h.digest()
            prev = digest
            hashes.append(digest.hex())
        return hashes

    @staticmethod
    def _sort_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        def key_fn(item: dict[str, Any]) -> str:
            fn = item.get("function")
            if isinstance(fn, dict) and isinstance(fn.get("name"), str):
                return str(fn["name"])
            return str(item.get("name", ""))

        return sorted(tools, key=key_fn)
