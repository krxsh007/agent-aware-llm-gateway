"""Gateway configuration backed by Pydantic BaseSettings."""

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

EngineType = Literal["vllm", "llama_cpp", "ollama", "mock"]


class UpstreamConfig(BaseModel):
    """Configuration for a single inference upstream worker."""

    id: str = Field(min_length=1, max_length=64)
    url: str = Field(min_length=1)
    weight: int = Field(default=1, ge=1)
    max_inflight: int = Field(default=64, ge=1)
    engine_type: EngineType = "mock"
    health_path: str = "/v1/models"


class ModelPricing(BaseModel):
    """Per-1M-token USD pricing for uncached input, cached input, and output."""

    input_per_1m: float = Field(default=0.50, ge=0.0)
    cached_input_per_1m: float = Field(default=0.125, ge=0.0)
    output_per_1m: float = Field(default=1.50, ge=0.0)


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gateway_env: Literal["dev", "prod"] = "dev"
    log_level: str = "INFO"
    admin_key: SecretStr = Field(default=SecretStr("gw_admin_dev_secret_change_me"))
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )

    # Database
    database_url: str = "postgresql+asyncpg://gateway:gateway@localhost:5432/llm_gateway"
    db_pool_size: int = Field(default=10, ge=1)
    db_max_overflow: int = Field(default=20, ge=0)

    # Redis & Rate Limiting
    redis_url: str = "redis://localhost:6379/0"
    rate_limit_fail_open: bool = False
    rate_limit_default_reserve: int = Field(default=1024, ge=1)
    rate_limit_max_reserve_cap: int = Field(default=8192, ge=1)
    auth_cache_ttl_sec: int = Field(default=30, ge=0)

    # Upstreams
    upstreams: list[UpstreamConfig] = Field(
        default_factory=lambda: [
            UpstreamConfig(
                id="mock-1",
                url="http://localhost:8001",
                weight=1,
                max_inflight=64,
                engine_type="mock",
            )
        ]
    )

    # Timeouts & Reliability
    upstream_connect_timeout_sec: float = Field(default=5.0, gt=0.0)
    upstream_read_timeout_sec: float = Field(default=60.0, gt=0.0)
    upstream_write_timeout_sec: float = Field(default=10.0, gt=0.0)
    upstream_pool_timeout_sec: float = Field(default=5.0, gt=0.0)
    retry_max_attempts: int = Field(default=2, ge=0)
    retry_base_delay_sec: float = Field(default=0.1, ge=0.0)
    retry_max_delay_sec: float = Field(default=2.0, gt=0.0)
    cb_failure_threshold: int = Field(default=5, ge=1)
    cb_error_rate_threshold: float = Field(default=0.5, gt=0.0, le=1.0)
    cb_window_size: int = Field(default=20, ge=1)
    cb_open_timeout_sec: float = Field(default=15.0, gt=0.0)
    health_check_interval_sec: float = Field(default=10.0, gt=0.0)
    shutdown_drain_timeout_sec: float = Field(default=30.0, ge=0.0)

    # Cache Analyzer & Routing
    cache_block_size: int = Field(default=16, ge=1)
    cache_session_ttl_sec: int = Field(default=3600, ge=1)
    cache_max_stored_tokens: int = Field(default=131072, ge=256)
    router_load_factor: float = Field(default=1.25, ge=1.0)
    router_vnodes: int = Field(default=150, ge=1)
    vllm_tenant_isolation: bool = True
    model_tokenizers: dict[str, str] = Field(
        default_factory=lambda: {"default": "tiktoken:cl100k_base"}
    )

    # Batch Writer
    log_batch_size: int = Field(default=100, ge=1)
    log_flush_interval_sec: float = Field(default=1.0, gt=0.0)
    log_queue_maxsize: int = Field(default=10000, ge=1)

    # Pricing
    model_pricing: dict[str, ModelPricing] = Field(
        default_factory=lambda: {
            "default": ModelPricing(),
        }
    )

    def get_pricing(self, model: str) -> ModelPricing:
        """Return exact model pricing or fallback to default."""
        return self.model_pricing.get(model) or self.model_pricing.get("default", ModelPricing())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()
