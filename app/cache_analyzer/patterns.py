"""Static and turn-over-turn cache-busting anti-pattern detectors (Section 4.3)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from app.schemas.internal import DetectedPattern
from app.schemas.openai import ChatCompletionRequest, ChatMessage

# Volatile timestamp & ID patterns
TIMESTAMP_PATTERNS = [
    re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"),
    re.compile(r"\b1[6-9]\d{8}(?:\.\d+)?\b"),
    re.compile(
        r"(?i)\b(?:current\s+(?:time|date|timestamp)|today(?:'s)?\s+date|utc\s+now)\s*[:=]"
    ),
]

VOLATILE_ID_PATTERNS = [
    re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
    re.compile(r"(?i)\b(?:request_id|trace_id|correlation_id|span_id|run_id)\s*[:=]\s*[\w-]+"),
    re.compile(r"\b[0-9a-fA-F]{24,64}\b"),
]

WHITESPACE_DRIFT_RE = re.compile(r"(?:[ \t]+\n|\n{3,}|^\s+|\s+$)")


@dataclass
class PriorSessionSnapshot:
    """Minimal turn N-1 metadata stored in Redis for trajectory diffing."""

    turn_index: int
    prompt_tokens: int
    token_ids: list[int]
    system_hash: str | None
    tool_schema_fingerprint: str | None
    sorted_tool_fingerprint: str | None
    message_hashes: list[str]


def _extract_text(msg: ChatMessage) -> str:
    if isinstance(msg.content, str):
        return msg.content
    if isinstance(msg.content, list):
        parts: list[str] = []
        for item in msg.content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return ""


def _dict_keys_unsorted(obj: Any) -> bool:
    """Return True if any nested dict has keys not in sorted order."""
    if isinstance(obj, dict):
        keys = list(obj.keys())
        if keys != sorted(keys):
            return True
        return any(_dict_keys_unsorted(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_dict_keys_unsorted(item) for item in obj)
    return False


def _tools_array_unsorted(tools: list[dict[str, Any]]) -> bool:
    names: list[str] = []
    for item in tools:
        fn = item.get("function")
        if isinstance(fn, dict) and isinstance(fn.get("name"), str):
            names.append(fn["name"])
        elif isinstance(item.get("name"), str):
            names.append(item["name"])
    return len(names) > 1 and names != sorted(names)


def detect_cache_patterns(
    request: ChatCompletionRequest,
    *,
    system_hash: str | None,
    tool_schema_fingerprint: str | None,
    sorted_tool_fingerprint: str | None,
    message_hashes: list[str],
    prior: PriorSessionSnapshot | None = None,
) -> list[DetectedPattern]:
    """Run all 7 diagnostic rules from Section 4.3."""
    detected: list[DetectedPattern] = []

    # Build prefix text from system/developer + early messages (~first 256 tokens / 1024 chars)
    prefix_segments: list[tuple[str, str]] = []
    char_budget = 1024
    for idx, msg in enumerate(request.messages):
        txt = _extract_text(msg)
        if not txt:
            continue
        if msg.role in ("system", "developer"):
            prefix_segments.append((f"messages[{idx}]({msg.role})", txt))
        elif char_budget > 0:
            prefix_segments.append((f"messages[{idx}]({msg.role})", txt[:char_budget]))
            char_budget -= len(txt)

    # 1. LEADING_TIMESTAMP
    for loc, txt in prefix_segments:
        if any(p.search(txt) for p in TIMESTAMP_PATTERNS):
            detected.append(
                DetectedPattern(
                    rule_id="LEADING_TIMESTAMP",
                    severity="high",
                    location=loc,
                    suggestion=(
                        "Move timestamps/dates out of the system prompt or prefix into the "
                        "latest user/tool message or enable X-Cache-Optimize: true."
                    ),
                )
            )
            break

    # 2. VOLATILE_ID_IN_PREFIX
    for loc, txt in prefix_segments:
        if any(p.search(txt) for p in VOLATILE_ID_PATTERNS):
            detected.append(
                DetectedPattern(
                    rule_id="VOLATILE_ID_IN_PREFIX",
                    severity="high",
                    location=loc,
                    suggestion=(
                        "Remove UUIDs, trace IDs, or random hex tokens from the static prompt "
                        "prefix; pass them in HTTP headers or trailing metadata."
                    ),
                )
            )
            break

    # 3. UNSORTED_TOOL_SCHEMA
    tools_list = request.tools or request.functions
    if tools_list:
        unsorted = _tools_array_unsorted(tools_list) or _dict_keys_unsorted(tools_list)
        reordered_vs_prior = (
            prior is not None
            and prior.sorted_tool_fingerprint is not None
            and sorted_tool_fingerprint == prior.sorted_tool_fingerprint
            and tool_schema_fingerprint != prior.tool_schema_fingerprint
        )
        if unsorted or reordered_vs_prior:
            detected.append(
                DetectedPattern(
                    rule_id="UNSORTED_TOOL_SCHEMA",
                    severity="high",
                    location="tools" if request.tools else "functions",
                    suggestion=(
                        "Sort tool definitions by name and recursively sort JSON schema keys, "
                        "or pass X-Cache-Optimize: true."
                    ),
                )
            )

    # 4. DYNAMIC_SYSTEM_MUTATION
    if (
        prior is not None
        and prior.system_hash is not None
        and system_hash is not None
        and system_hash != prior.system_hash
    ):
        detected.append(
            DetectedPattern(
                rule_id="DYNAMIC_SYSTEM_MUTATION",
                severity="high",
                location="messages[system]",
                suggestion=(
                    "Keep the system prompt byte-identical across turns; inject per-turn state "
                    "into the newest message instead."
                ),
            )
        )

    # 5 & 6. PREFIX_RAG_INJECTION & MID_HISTORY_MUTATION
    if prior is not None and len(prior.message_hashes) > 0:
        prev_hashes = prior.message_hashes
        curr_hashes = message_hashes

        # Check if an earlier message shifted downstream in curr_hashes (prefix injection)
        injected = False
        if len(curr_hashes) > len(prev_hashes):
            for prev_idx in range(min(len(prev_hashes), len(curr_hashes))):
                if curr_hashes[prev_idx] != prev_hashes[prev_idx]:
                    # Did the old message move downstream in curr_hashes?
                    if prev_hashes[prev_idx] in curr_hashes[prev_idx + 1 :]:
                        injected = True
                        detected.append(
                            DetectedPattern(
                                rule_id="PREFIX_RAG_INJECTION",
                                severity="high",
                                location=f"messages[{prev_idx}]",
                                suggestion=(
                                    "Append retrieved RAG context after prior conversation turns "
                                    "instead of inserting it ahead of stable history."
                                ),
                            )
                        )
                    break

        if not injected:
            compare_upto = min(len(prev_hashes), len(curr_hashes))
            for idx in range(compare_upto):
                if curr_hashes[idx] != prev_hashes[idx]:
                    role = request.messages[idx].role
                    # Ignore system prompt here (already covered by DYNAMIC_SYSTEM_MUTATION)
                    if role in ("system", "developer"):
                        continue
                    detected.append(
                        DetectedPattern(
                            rule_id="MID_HISTORY_MUTATION",
                            severity="medium",
                            location=f"messages[{idx}]({role})",
                            suggestion=(
                                "Avoid editing, truncating, or reformatting historical assistant "
                                "or tool messages in-place; append new turns strictly."
                            ),
                        )
                    )
                    break

    # 7. CHAT_TEMPLATE_WHITESPACE_DRIFT
    for idx, msg in enumerate(request.messages):
        if msg.role not in ("system", "developer"):
            continue
        txt = _extract_text(msg)
        if txt and WHITESPACE_DRIFT_RE.search(txt):
            detected.append(
                DetectedPattern(
                    rule_id="CHAT_TEMPLATE_WHITESPACE_DRIFT",
                    severity="low",
                    location=f"messages[{idx}]({msg.role})",
                    suggestion=(
                        "Strip leading/trailing whitespace and redundant blank lines from static "
                        "system blocks to preserve token boundaries."
                    ),
                )
            )
            break
    else:
        if tools_list:
            raw_tools_str = json.dumps(tools_list)
            if "  " in raw_tools_str and any(
                isinstance(t.get("function", {}).get("description"), str)
                and WHITESPACE_DRIFT_RE.search(t["function"]["description"])
                for t in tools_list
                if isinstance(t, dict)
            ):
                detected.append(
                    DetectedPattern(
                        rule_id="CHAT_TEMPLATE_WHITESPACE_DRIFT",
                        severity="low",
                        location="tools",
                        suggestion="Normalize trailing/excessive whitespace in tool descriptions.",
                    )
                )

    return detected
