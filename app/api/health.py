"""Liveness and readiness operational endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.reliability.circuit_breaker import CircuitBreakerRegistry, CircuitState
from app.reliability.shutdown import ShutdownCoordinator

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def health_live() -> dict[str, str]:
    """Return 200 OK when the ASGI event loop is responsive."""
    return {"status": "live"}


@router.get("/health/ready")
async def health_ready(request: Request) -> JSONResponse:
    """Return 200 OK when not draining and at least one upstream circuit is usable."""
    shutdown: ShutdownCoordinator | None = getattr(request.app.state, "shutdown", None)
    if shutdown is not None and shutdown.is_draining:
        return JSONResponse(status_code=503, content={"status": "draining"})

    cb_registry: CircuitBreakerRegistry | None = getattr(
        request.app.state, "circuit_breakers", None
    )
    if cb_registry is not None:
        states = cb_registry.all_states()
        usable = any(s != CircuitState.OPEN for s in states.values())
        if not usable:
            return JSONResponse(status_code=503, content={"status": "no_healthy_upstreams"})

    return JSONResponse(status_code=200, content={"status": "ready"})
