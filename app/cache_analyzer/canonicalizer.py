"""Opt-in deterministic prompt and tool-schema canonicalization (X-Cache-Optimize: true)."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from typing import Any

from app.cache_analyzer.patterns import TIMESTAMP_PATTERNS, VOLATILE_ID_PATTERNS
from app.schemas.internal import CanonicalizationDiff
from app.schemas.openai import ChatCompletionRequest, ChatMessage

VOLATILE_MARKER = "[Volatile Context]"


def _sort_nested(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _sort_nested(obj[k]) for k in sorted(obj.keys())}
    if isinstance(obj, list):
        return [_sort_nested(item) for item in obj]
    return obj


def _tool_sort_key(tool: Any) -> str:
    if isinstance(tool, dict):
        fn = tool.get("function")
        if isinstance(fn, dict) and isinstance(fn.get("name"), str):
            return str(fn["name"])
        if isinstance(tool.get("name"), str):
            return str(tool["name"])
    return ""


def _normalize_whitespace(text: str) -> str:
    # Strip trailing spaces on each line, collapse 3+ newlines to 2, trim edges
    cleaned = re.sub(r"[ \t]+\n", "\n", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _is_volatile_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    return any(p.search(stripped) for p in TIMESTAMP_PATTERNS) or any(
        p.search(stripped) for p in VOLATILE_ID_PATTERNS
    )


def _hoist_volatile_from_text(text: str) -> tuple[str, list[str]]:
    lines = text.splitlines()
    kept: list[str] = []
    hoisted: list[str] = []
    for line in lines:
        if _is_volatile_line(line):
            hoisted.append(line.strip())
        else:
            kept.append(line)
    return "\n".join(kept), hoisted


def _append_volatile_block(msg: ChatMessage, hoisted_lines: list[str]) -> None:
    if not hoisted_lines:
        return
    block = f"{VOLATILE_MARKER}\n" + "\n".join(hoisted_lines)
    if isinstance(msg.content, str):
        if VOLATILE_MARKER in msg.content:
            return
        sep = "\n\n" if msg.content.strip() else ""
        msg.content = f"{msg.content}{sep}{block}"
    elif isinstance(msg.content, list):
        for part in msg.content:
            if (
                isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
                and VOLATILE_MARKER in part["text"]
            ):
                return
        msg.content.append({"type": "text", "text": block})
    elif msg.content is None:
        msg.content = block


def canonicalize_request(
    request: ChatCompletionRequest,
) -> tuple[ChatCompletionRequest, CanonicalizationDiff]:
    """Apply deterministic, idempotent canonicalization transforms to a request copy."""
    cloned = ChatCompletionRequest.model_validate(deepcopy(request.model_dump(exclude_none=True)))
    transforms: list[str] = []
    tools_sorted = False
    whitespace_normalized = False
    hoisted_all: list[str] = []

    # 1. Sort tool schemas & list order (compare JSON strings since dict == ignores key order)
    if cloned.tools:
        sorted_tools = sorted((_sort_nested(t) for t in cloned.tools), key=_tool_sort_key)
        if json.dumps(sorted_tools) != json.dumps(cloned.tools):
            cloned.tools = sorted_tools
            tools_sorted = True
            transforms.append("SORT_TOOL_SCHEMA")
        for tool in cloned.tools:
            fn = tool.get("function") if isinstance(tool, dict) else None
            if isinstance(fn, dict) and isinstance(fn.get("description"), str):
                norm = _normalize_whitespace(fn["description"])
                if norm != fn["description"]:
                    fn["description"] = norm
                    whitespace_normalized = True

    if cloned.functions:
        sorted_funcs = sorted((_sort_nested(f) for f in cloned.functions), key=_tool_sort_key)
        if json.dumps(sorted_funcs) != json.dumps(cloned.functions):
            cloned.functions = sorted_funcs
            tools_sorted = True
            if "SORT_TOOL_SCHEMA" not in transforms:
                transforms.append("SORT_TOOL_SCHEMA")

    # 2. Hoist volatile lines from system/developer messages & normalize whitespace
    for msg in cloned.messages:
        if msg.role not in ("system", "developer"):
            continue
        if isinstance(msg.content, str):
            remaining, hoisted = _hoist_volatile_from_text(msg.content)
            hoisted_all.extend(hoisted)
            norm = _normalize_whitespace(remaining)
            if norm != remaining or (hoisted and remaining != msg.content):
                if norm != remaining:
                    whitespace_normalized = True
                msg.content = norm
        elif isinstance(msg.content, list):
            for part in msg.content:
                if (
                    isinstance(part, dict)
                    and part.get("type") == "text"
                    and isinstance(part.get("text"), str)
                ):
                    remaining, hoisted = _hoist_volatile_from_text(part["text"])
                    hoisted_all.extend(hoisted)
                    norm = _normalize_whitespace(remaining)
                    if norm != remaining:
                        whitespace_normalized = True
                    part["text"] = norm

    if hoisted_all and cloned.messages:
        # Append to the final message so static system + prior conversation history remain intact
        _append_volatile_block(cloned.messages[-1], hoisted_all)
        transforms.append("HOIST_VOLATILE_PREFIX")

    if whitespace_normalized:
        transforms.append("NORMALIZE_WHITESPACE")

    diff = CanonicalizationDiff(
        applied=bool(transforms),
        transforms=transforms,
        hoisted_lines_count=len(hoisted_all),
        tools_sorted=tools_sorted,
        whitespace_normalized=whitespace_normalized,
    )
    return cloned, diff


def compute_vllm_cache_salt(api_key_id: str) -> str:
    """Compute a 16-hex-char tenant isolation cache_salt for vLLM APC."""
    return hashlib.sha256(api_key_id.encode("utf-8")).hexdigest()[:16]
