"""SQLAlchemy 2.0 ORM models matching Section 4.2 schema."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import JSON


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


JSONVariant = JSONB().with_variant(JSON(), "sqlite")


class APIKey(Base):
    """API keys authenticated via SHA-256 hash."""

    __tablename__ = "api_keys"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    rate_limit_tpm: Mapped[int] = mapped_column(Integer, nullable=False)
    rate_limit_rpm: Mapped[int] = mapped_column(Integer, nullable=False)
    burst_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    request_logs: Mapped[list[RequestLog]] = relationship(back_populates="api_key")


class RequestLog(Base):
    """Per-request execution and token accounting telemetry."""

    __tablename__ = "request_logs"
    __table_args__ = (
        Index("ix_request_logs_api_key_created", "api_key_id", "created_at"),
        Index("ix_request_logs_session_created", "session_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), unique=True, nullable=False)
    api_key_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("api_keys.id"), index=True, nullable=False
    )
    session_id: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    upstream_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    stream: Mapped[bool] = mapped_column(Boolean, nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    estimated_cached_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    engine_cached_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ttft_ms: Mapped[float | None] = mapped_column(Double, nullable=True)
    total_latency_ms: Mapped[float] = mapped_column(Double, nullable=False)
    gateway_overhead_ms: Mapped[float] = mapped_column(Double, nullable=False)
    cache_optimized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    disconnect_aborted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    estimated_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 8), nullable=False, default=Decimal("0")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), index=True, nullable=False, server_default=func.now()
    )

    api_key: Mapped[APIKey] = relationship(back_populates="request_logs")
    cache_diagnostic: Mapped[CacheDiagnostic | None] = relationship(
        back_populates="request_log", uselist=False, cascade="all, delete-orphan"
    )


class CacheDiagnostic(Base):
    """Turn-over-turn prefix-cache analysis and detected anti-patterns."""

    __tablename__ = "cache_diagnostics"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_log_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("request_logs.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    session_id: Mapped[str | None] = mapped_column(String(128), index=True, nullable=True)
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prefix_hash_256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prefix_hash_512: Mapped[str | None] = mapped_column(String(64), nullable=True)
    divergence_token_offset: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wasted_prefill_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    detected_patterns: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONVariant, nullable=False, default=list
    )
    canonicalization_applied: Mapped[list[str]] = mapped_column(
        JSONVariant, nullable=False, default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    request_log: Mapped[RequestLog] = relationship(back_populates="cache_diagnostic")
