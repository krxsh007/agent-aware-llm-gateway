"""FastAPI application factory and lifespan hooks."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import Settings, get_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage startup and shutdown lifecycle for gateway resources."""
    settings: Settings = app.state.settings
    _ = settings
    yield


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

    return app


app = create_app()
