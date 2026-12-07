"""Bounded-load consistent hashing upstream router over prefix hashes."""

from __future__ import annotations

import hashlib
import math
from bisect import bisect_right

from app.config import UpstreamConfig
from app.reliability.circuit_breaker import CircuitBreakerRegistry


def _ring_hash(key: str) -> int:
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


class ConsistentPrefixRouter:
    """Routes requests with shared prefix hashes to sticky upstreams with bounded load caps."""

    def __init__(
        self,
        upstreams: list[UpstreamConfig],
        *,
        vnodes_per_weight: int = 150,
        load_factor: float = 1.25,
        circuit_breakers: CircuitBreakerRegistry | None = None,
    ) -> None:
        self._upstreams = {u.id: u for u in upstreams}
        self._load_factor = load_factor
        self._circuit_breakers = circuit_breakers
        self._inflight: dict[str, int] = {u.id: 0 for u in upstreams}

        ring_entries: list[tuple[int, str]] = []
        for u in upstreams:
            vnode_count = max(1, vnodes_per_weight * u.weight)
            for i in range(vnode_count):
                ring_entries.append((_ring_hash(f"{u.id}#vn{i}"), u.id))
        ring_entries.sort(key=lambda item: item[0])

        self._ring_keys = [item[0] for item in ring_entries]
        self._ring_nodes = [item[1] for item in ring_entries]

    def get_inflight(self, upstream_id: str) -> int:
        return self._inflight.get(upstream_id, 0)

    def acquire_inflight(self, upstream_id: str) -> None:
        self._inflight[upstream_id] = self._inflight.get(upstream_id, 0) + 1

    def release_inflight(self, upstream_id: str) -> None:
        cur = self._inflight.get(upstream_id, 0)
        if cur > 0:
            self._inflight[upstream_id] = cur - 1

    def select_upstream(
        self,
        routing_key: str,
        excluded_ids: set[str] | None = None,
    ) -> UpstreamConfig | None:
        """Select primary prefix-sticky upstream unless circuit is open or load exceeds cap."""
        excluded = excluded_ids or set()
        eligible_ids = [
            uid
            for uid in self._upstreams
            if uid not in excluded
            and (self._circuit_breakers is None or self._circuit_breakers.is_available(uid))
        ]
        if not eligible_ids:
            return None

        eligible_set = set(eligible_ids)
        total_inflight = sum(self._inflight.get(uid, 0) for uid in eligible_ids)
        max_load = math.ceil(max(1, total_inflight) / len(eligible_ids) * self._load_factor)

        if self._ring_keys and routing_key:
            start_idx = bisect_right(self._ring_keys, _ring_hash(routing_key)) % len(
                self._ring_keys
            )
            seen: set[str] = set()
            n = len(self._ring_keys)
            for offset in range(n):
                uid = self._ring_nodes[(start_idx + offset) % n]
                if uid in seen or uid not in eligible_set:
                    continue
                seen.add(uid)
                cfg = self._upstreams[uid]
                cur_load = self._inflight.get(uid, 0)
                cap = min(cfg.max_inflight, max_load)
                if cur_load < cap and (
                    self._circuit_breakers is None or self._circuit_breakers.try_acquire(uid)
                ):
                    return cfg
                if len(seen) == len(eligible_set):
                    break

        # Fallback: least-loaded eligible upstream
        eligible_ids.sort(key=lambda uid: self._inflight.get(uid, 0))
        for uid in eligible_ids:
            if self._circuit_breakers is None or self._circuit_breakers.try_acquire(uid):
                return self._upstreams[uid]
        return None
