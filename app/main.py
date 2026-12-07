"""FastAPI application factory and lifespan hooks."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.admin import router as admin_router
from app.api.health import router as health_router
from app.api.v1_proxy import router as v1_proxy_router
from app.auth.dependency import APIKeyCache
from app.cache_analyzer.diff_engine import SessionDiffEngine
from app.cache_analyzer.router import ConsistentPrefixRouter
from app.cache_analyzer.tokenizer import TokenizerAdapter
from app.config import Settings, get_settings
from app.db.batch_writer import AsyncBatchWriter
from app.db.repositories import APIKeyRepository, TelemetryRepository
from app.db.session import DatabaseManager
from app.proxy.http_client import UpstreamHTTPPool
from app.proxy.service import ProxyService
from app.ratelimit.limiter import TokenBucketLimiter
from app.ratelimit.redis_client import RedisManager
from app.reliability.circuit_breaker import CircuitBreakerRegistry
from app.reliability.health_checker import HealthChecker
from app.reliability.shutdown import ShutdownCoordinator


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage startup and shutdown lifecycle for gateway resources."""
    settings: Settings = app.state.settings

    db = DatabaseManager(settings)
    api_key_repo = APIKeyRepository(db.session_factory)
    telemetry_repo = TelemetryRepository(
        db.session_factory, default_pricing=settings.get_pricing("default")
    )
    api_key_cache = APIKeyCache(ttl_sec=settings.auth_cache_ttl_sec)
    batch_writer = AsyncBatchWriter(
        db.session_factory,
        batch_size=settings.log_batch_size,
        flush_interval_sec=settings.log_flush_interval_sec,
        maxsize=settings.log_queue_maxsize,
    )
    batch_writer.start()

    redis_mgr = RedisManager(settings.redis_url)
    rate_limiter = TokenBucketLimiter(
        redis_mgr.client,
        fail_open=settings.rate_limit_fail_open,
    )

    http_pool = UpstreamHTTPPool(settings)
    http_pool.start()

    circuit_breakers = CircuitBreakerRegistry(
        [u.id for u in settings.upstreams],
        failure_threshold=settings.cb_failure_threshold,
        error_rate_threshold=settings.cb_error_rate_threshold,
        window_size=settings.cb_window_size,
        open_timeout_sec=settings.cb_open_timeout_sec,
    )
    health_checker = HealthChecker(
        settings.upstreams,
        http_pool.client,
        interval_sec=settings.health_check_interval_sec,
    )
    health_checker.start()

    shutdown = ShutdownCoordinator(drain_timeout_sec=settings.shutdown_drain_timeout_sec)

    tokenizer = TokenizerAdapter(
        model_tokenizers=settings.model_tokenizers,
        block_size=settings.cache_block_size,
    )
    diff_engine = SessionDiffEngine(
        tokenizer=tokenizer,
        redis_client=redis_mgr.client,
        block_size=settings.cache_block_size,
        session_ttl_sec=settings.cache_session_ttl_sec,
        max_stored_tokens=settings.cache_max_stored_tokens,
    )
    prefix_router = ConsistentPrefixRouter(
        settings.upstreams,
        vnodes_per_weight=settings.router_vnodes,
        load_factor=settings.router_load_factor,
        circuit_breakers=circuit_breakers,
    )

    app.state.db = db
    app.state.api_key_repo = api_key_repo
    app.state.telemetry_repo = telemetry_repo
    app.state.api_key_cache = api_key_cache
    app.state.batch_writer = batch_writer
    app.state.redis_mgr = redis_mgr
    app.state.rate_limiter = rate_limiter
    app.state.http_pool = http_pool
    app.state.circuit_breakers = circuit_breakers
    app.state.health_checker = health_checker
    app.state.shutdown = shutdown
    app.state.tokenizer = tokenizer
    app.state.diff_engine = diff_engine
    app.state.prefix_router = prefix_router
    app.state.proxy_service = ProxyService(
        settings=settings,
        http_pool=http_pool,
        batch_writer=batch_writer,
        rate_limiter=rate_limiter,
        circuit_breakers=circuit_breakers,
        health_checker=health_checker,
        shutdown=shutdown,
        diff_engine=diff_engine,
        prefix_router=prefix_router,
    )

    try:
        yield
    finally:
        await shutdown.start_drain()
        await health_checker.stop()
        await batch_writer.stop()
        await http_pool.aclose()
        await redis_mgr.aclose()
        await db.dispose()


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

    app.include_router(health_router)
    app.include_router(v1_proxy_router)
    app.include_router(admin_router)

    return app


app = create_app()
