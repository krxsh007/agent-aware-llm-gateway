"""Liveness, readiness, and Prometheus /metrics endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text

from app.db.session import DatabaseManager
from app.observability.metrics import gateway_upstream_circuit_state
from app.ratelimit.redis_client import RedisManager
from app.reliability.circuit_breaker import CircuitBreakerRegistry, CircuitState
from app.reliability.shutdown import ShutdownCoordinator

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def health_live() -> dict[str, str]:
    """Return 200 OK when the ASGI event loop is responsive."""
    return {"status": "live"}


@router.get("/health/ready")
async def health_ready(request: Request) -> JSONResponse:
    """Verify non-draining state, PostgreSQL, Redis, and at least one usable upstream."""
    shutdown: ShutdownCoordinator | None = getattr(request.app.state, "shutdown", None)
    if shutdown is not None and shutdown.is_draining:
        return JSONResponse(status_code=503, content={"status": "draining"})

    checks: dict[str, str] = {}
    ready = True

    cb_registry: CircuitBreakerRegistry | None = getattr(
        request.app.state, "circuit_breakers", None
    )
    if cb_registry is not None:
        states = cb_registry.all_states()
        usable = any(s != CircuitState.OPEN for s in states.values())
        checks["upstreams"] = "ok" if usable else "all_circuits_open"
        if not usable:
            ready = False

    db: DatabaseManager | None = getattr(request.app.state, "db", None)
    if db is not None:
        try:
            async with db.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            checks["postgres"] = "ok"
        except Exception as exc:
            checks["postgres"] = f"error: {type(exc).__name__}"
            ready = False

    redis_mgr: RedisManager | None = getattr(request.app.state, "redis_mgr", None)
    if redis_mgr is not None:
        try:
            await redis_mgr.ping()
            checks["redis"] = "ok"
        except Exception as exc:
            checks["redis"] = f"error: {type(exc).__name__}"
            ready = False

    if not ready:
        return JSONResponse(status_code=503, content={"status": "not_ready", "checks": checks})
    return JSONResponse(status_code=200, content={"status": "ready", "checks": checks})


@router.get("/metrics")
async def metrics(request: Request) -> Response:
    """Expose Prometheus metrics in text exposition format."""
    cb_registry: CircuitBreakerRegistry | None = getattr(
        request.app.state, "circuit_breakers", None
    )
    if cb_registry is not None:
        for uid, state in cb_registry.all_states().items():
            gateway_upstream_circuit_state.labels(upstream_id=uid).set(int(state))

    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
