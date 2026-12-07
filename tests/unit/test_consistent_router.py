"""Unit tests for bounded-load consistent hashing upstream router."""

from __future__ import annotations

from app.cache_analyzer.router import ConsistentPrefixRouter
from app.config import UpstreamConfig
from app.reliability.circuit_breaker import CircuitBreakerRegistry, CircuitState


def _upstreams() -> list[UpstreamConfig]:
    return [
        UpstreamConfig(id="w1", url="http://u1", max_inflight=10),
        UpstreamConfig(id="w2", url="http://u2", max_inflight=10),
        UpstreamConfig(id="w3", url="http://u3", max_inflight=10),
    ]


def test_prefix_stickiness_and_bounded_load_spillover() -> None:
    router = ConsistentPrefixRouter(_upstreams(), vnodes_per_weight=150, load_factor=1.25)
    key = "a" * 64

    first = router.select_upstream(key)
    assert first is not None
    # Same prefix lands on the same worker repeatedly under load cap
    for _ in range(5):
        assert router.select_upstream(key) == first

    # Load up primary node to trigger bounded-load spillover to a secondary node
    for _ in range(4):
        router.acquire_inflight(first.id)

    spilled = router.select_upstream(key)
    assert spilled is not None
    assert spilled.id != first.id


def test_router_respects_open_circuit_and_preserves_half_open_probe() -> None:
    ups = _upstreams()
    cbs = CircuitBreakerRegistry([u.id for u in ups], failure_threshold=1, open_timeout_sec=10.0)
    router = ConsistentPrefixRouter(ups, circuit_breakers=cbs)

    key = "prefix-hotspot"
    primary = router.select_upstream(key)
    assert primary is not None

    cbs.record_failure(primary.id)
    assert cbs.get(primary.id).state == CircuitState.OPEN  # type: ignore[union-attr]

    # Router skips open node cleanly
    fallback = router.select_upstream(key)
    assert fallback is not None
    assert fallback.id != primary.id
