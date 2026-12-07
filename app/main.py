"""FastAPI application factory and lifespan hooks."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1_proxy import router as v1_proxy_router
from app.config import Settings, get_settings
from app.proxy.http_client import UpstreamHTTPPool
from app.proxy.service import ProxyService


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage startup and shutdown lifecycle for gateway resources."""
    settings: Settings = app.state.settings
    http_pool = UpstreamHTTPPool(settings)
    http_pool.start()
    app.state.http_pool = http_pool
    app.state.proxy_service = ProxyService(settings=settings, http_pool=http_pool)

    try:
        yield
    finally:
        await http_pool.aclose()


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct and configure the FastAPI gateway application."""
    resolved_settings = settings or get_settings()
    app = FastAPI(
        title="Agent-Aware LLM Gateway",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(v1_proxy_router)

    return app


app = create_app()
