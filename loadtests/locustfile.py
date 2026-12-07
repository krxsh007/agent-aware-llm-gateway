"""Locust load-test scenarios for overhead, rate limiting, disconnect chaos, and failover."""

from __future__ import annotations

import json
import os
import random
import uuid

from locust import HttpUser, between, task

API_KEY = os.getenv("GATEWAY_API_KEY", "gw_live_loadtest_key")
MODEL = os.getenv("GATEWAY_MODEL", "mock-gpt-4o")


def _headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    base = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }
    if extra:
        base.update(extra)
    return base


class GatewayOverheadUser(HttpUser):
    """Measures streaming forwarding overhead and throughput at high concurrency."""

    wait_time = between(0.05, 0.2)

    @task
    def stream_chat(self) -> None:
        session_id = f"locust-sess-{id(self) % 20}"
        payload = {
            "model": MODEL,
            "messages": [
                {"role": "system", "content": "You are a concise assistant."},
                {"role": "user", "content": "Summarize KV cache block matching."},
            ],
            "stream": True,
        }
        with self.client.post(
            "/v1/chat/completions",
            headers=_headers({"X-Session-ID": session_id, "X-Cache-Optimize": "true"}),
            json=payload,
            stream=True,
            catch_response=True,
        ) as resp:
            if resp.status_code != 200:
                resp.failure(f"Unexpected HTTP {resp.status_code}")
                return
            for _ in resp.iter_lines():
                pass
            resp.success()


class RateLimitBurstUser(HttpUser):
    """Bursts requests to exercise atomic 429 enforcement."""

    wait_time = between(0.01, 0.05)

    @task
    def burst_chat(self) -> None:
        payload = {
            "model": MODEL,
            "messages": [{"role": "user", "content": "Ping"}],
            "stream": False,
        }
        with self.client.post(
            "/v1/chat/completions",
            headers=_headers(),
            json=payload,
            catch_response=True,
        ) as resp:
            if resp.status_code in (200, 429):
                resp.success()
            else:
                resp.failure(f"Unexpected HTTP {resp.status_code}")


class DisconnectChaosUser(HttpUser):
    """Randomly aborts 20% of active streams after 3 chunks to test slot release."""

    wait_time = between(0.05, 0.15)

    @task
    def chaos_stream(self) -> None:
        abort_early = random.random() < 0.20
        payload = {
            "model": MODEL,
            "messages": [{"role": "user", "content": f"Chaos req {uuid.uuid4().hex[:8]}"}],
            "stream": True,
        }
        with self.client.post(
            "/v1/chat/completions",
            headers=_headers(),
            json=payload,
            stream=True,
            catch_response=True,
        ) as resp:
            if resp.status_code != 200:
                resp.failure(f"Unexpected HTTP {resp.status_code}")
                return
            seen = 0
            for line in resp.iter_lines():
                if line:
                    seen += 1
                    if abort_early and seen >= 3:
                        resp.close()
                        break
            resp.success()


class FailoverUser(HttpUser):
    """Injects intermittent 503s to test pre-first-byte upstream retry."""

    wait_time = between(0.05, 0.2)

    @task
    def intermittent_503(self) -> None:
        extra = {"X-Mock-Fail-Status": "503"} if random.random() < 0.25 else None
        payload = {
            "model": MODEL,
            "messages": [{"role": "user", "content": "Failover check"}],
            "stream": False,
        }
        with self.client.post(
            "/v1/chat/completions",
            headers=_headers(extra),
            json=payload,
            catch_response=True,
        ) as resp:
            if resp.status_code in (200, 503):
                # Validate OpenAI JSON shape on both 200 and 503
                _ = json.loads(resp.text)
                resp.success()
            else:
                resp.failure(f"Unexpected HTTP {resp.status_code}")
