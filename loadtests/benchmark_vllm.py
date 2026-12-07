"""Automated 10-turn agent trajectory benchmark comparing raw vs X-Cache-Optimize: true."""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from typing import Any

import httpx


def _build_tools(turn: int) -> list[dict[str, Any]]:
    tools = [
        {
            "type": "function",
            "function": {
                "name": "search_repo",
                "description": "Search code symbols and files in the repository.",
                "parameters": (
                    {"type": "object", "properties": {"query": {"type": "string"}}}
                    if turn % 2 == 0
                    else {"properties": {"query": {"type": "string"}}, "type": "object"}
                ),
            },
        },
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read file contents by path.",
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "run_tests",
                "description": "Execute unit or integration tests.",
                "parameters": {"type": "object", "properties": {"target": {"type": "string"}}},
            },
        },
    ]
    if turn % 2 == 1:
        tools.reverse()
    return tools


async def run_trajectory(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    api_key: str,
    model: str,
    optimize: bool,
    turns: int = 10,
) -> dict[str, Any]:
    static_block = " ".join(
        f"Rule {i}: Follow strict deterministic coding standards and cite file paths."
        for i in range(250)
    )
    history: list[dict[str, Any]] = []
    session_id = f"bench-{'opt' if optimize else 'raw'}-{int(time.time())}"

    prompt_tokens_list: list[int] = []
    cached_tokens_list: list[int] = []
    ttft_list: list[float] = []

    for turn in range(turns):
        sys_msg = {
            "role": "system",
            "content": (
                f"Current time: 2026-12-07T12:{turn:02d}:00Z\n"
                f"request_id=00000000-0000-4000-8000-{turn:012d}\n"
                f"{static_block}"
            ),
        }
        if turn == 0:
            history.append({"role": "user", "content": "Audit the proxy service module."})
        else:
            history.append({"role": "assistant", "content": f"Reviewed step {turn - 1}."})
            history.append({"role": "user", "content": f"Proceed to verification step {turn}."})

        t0 = time.monotonic()
        ttft_ms: float | None = None
        usage: dict[str, Any] = {}

        async with client.stream(
            "POST",
            f"{base_url.rstrip('/')}/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "X-Session-ID": session_id,
                "X-Cache-Optimize": "true" if optimize else "false",
            },
            json={
                "model": model,
                "tools": _build_tools(turn),
                "messages": [sys_msg, *history],
                "stream": True,
                "max_tokens": 64,
            },
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data: "):
                    continue
                raw = line[6:]
                if raw == "[DONE]":
                    break
                obj = json.loads(raw)
                choices = obj.get("choices") or []
                if choices and (choices[0].get("delta") or {}).get("content") and ttft_ms is None:
                    ttft_ms = (time.monotonic() - t0) * 1000.0
                if obj.get("usage"):
                    usage = obj["usage"]

        p_tok = int(usage.get("prompt_tokens", 0))
        c_tok = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0))
        prompt_tokens_list.append(p_tok)
        cached_tokens_list.append(c_tok)
        ttft_list.append(ttft_ms or ((time.monotonic() - t0) * 1000.0))

    total_prompt = sum(prompt_tokens_list)
    total_cached = sum(cached_tokens_list)
    sorted_ttft = sorted(ttft_list)
    p99_idx = min(len(sorted_ttft) - 1, int(0.99 * len(sorted_ttft)))

    return {
        "mode": "X-Cache-Optimize: true" if optimize else "Raw (unoptimized)",
        "turns": turns,
        "total_prompt_tokens": total_prompt,
        "total_cached_tokens": total_cached,
        "cache_hit_rate": round((total_cached / total_prompt) * 100.0, 2) if total_prompt else 0.0,
        "ttft_p50_ms": round(statistics.median(sorted_ttft), 2),
        "ttft_p99_ms": round(sorted_ttft[p99_idx], 2),
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark prefix-cache optimization impact.")
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--model", default="mock-gpt-4o")
    parser.add_argument("--turns", type=int, default=10)
    parser.add_argument("--json-out", default="benchmark_results.json")
    args = parser.parse_args()

    async with httpx.AsyncClient(timeout=60.0) as client:
        raw_res = await run_trajectory(
            client,
            base_url=args.url,
            api_key=args.api_key,
            model=args.model,
            optimize=False,
            turns=args.turns,
        )
        opt_res = await run_trajectory(
            client,
            base_url=args.url,
            api_key=args.api_key,
            model=args.model,
            optimize=True,
            turns=args.turns,
        )

    results = [raw_res, opt_res]
    with open(args.json_out, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    header = (
        "\n| Mode | Prompt Tokens | Cached Tokens | Cache Hit % | p50 TTFT (ms) | p99 TTFT (ms) |"
    )
    print(header)
    print("|---|---:|---:|---:|---:|---:|")
    for r in results:
        print(
            f"| {r['mode']} | {r['total_prompt_tokens']} | {r['total_cached_tokens']} | "
            f"{r['cache_hit_rate']}% | {r['ttft_p50_ms']} | {r['ttft_p99_ms']} |"
        )


if __name__ == "__main__":
    asyncio.run(main())
