"""Database repositories for API key lifecycle, usage metrics, and cache reports."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import ModelPricing
from app.db.models import APIKey, CacheDiagnostic, RequestLog
from app.schemas.admin import (
    CacheReportsResponse,
    OptimizationComparison,
    OptimizationModeStats,
    PatternReportItem,
    SessionSummaryItem,
    SessionTrajectoryResponse,
    SessionTurnItem,
    UsageSummaryResponse,
    UsageTimeseriesPoint,
    UsageTimeseriesResponse,
)


class APIKeyRepository:
    """CRUD and lookup operations for API keys."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def create_key(
        self,
        *,
        name: str,
        key_prefix: str,
        key_hash: str,
        rate_limit_tpm: int,
        rate_limit_rpm: int,
        burst_tokens: int,
    ) -> APIKey:
        async with self._session_factory() as session:
            key = APIKey(
                name=name,
                key_prefix=key_prefix,
                key_hash=key_hash,
                rate_limit_tpm=rate_limit_tpm,
                rate_limit_rpm=rate_limit_rpm,
                burst_tokens=burst_tokens,
                is_active=True,
            )
            session.add(key)
            await session.commit()
            await session.refresh(key)
            return key

    async def list_keys(self) -> list[APIKey]:
        async with self._session_factory() as session:
            stmt = select(APIKey).order_by(APIKey.created_at.desc())
            result = await session.execute(stmt)
            return list(result.scalars().all())

    async def get_active_by_hash(self, key_hash: str) -> APIKey | None:
        async with self._session_factory() as session:
            stmt = select(APIKey).where(
                APIKey.key_hash == key_hash,
                APIKey.is_active.is_(True),
            )
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def revoke_key(self, key_id: UUID) -> APIKey | None:
        async with self._session_factory() as session:
            stmt = select(APIKey).where(APIKey.id == key_id)
            result = await session.execute(stmt)
            key = result.scalar_one_or_none()
            if key is None:
                return None
            if key.is_active:
                key.is_active = False
                key.revoked_at = datetime.now(UTC)
                await session.commit()
                await session.refresh(key)
            return key


class TelemetryRepository:
    """SQL aggregations for /admin/usage and /admin/cache-reports."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        default_pricing: ModelPricing | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._default_pricing = default_pricing or ModelPricing()

    async def get_usage_summary(
        self,
        *,
        key_id: UUID | None = None,
        from_dt: datetime | None = None,
        to_dt: datetime | None = None,
    ) -> UsageSummaryResponse:
        conditions = []
        if key_id is not None:
            conditions.append(RequestLog.api_key_id == key_id)
        if from_dt is not None:
            conditions.append(RequestLog.created_at >= from_dt)
        if to_dt is not None:
            conditions.append(RequestLog.created_at <= to_dt)

        stmt = select(
            func.count(RequestLog.id),
            func.coalesce(func.sum(RequestLog.prompt_tokens), 0),
            func.coalesce(func.sum(RequestLog.completion_tokens), 0),
            func.coalesce(func.sum(RequestLog.estimated_cached_tokens), 0),
            func.coalesce(func.sum(RequestLog.engine_cached_tokens), 0),
            func.coalesce(func.sum(RequestLog.estimated_cost_usd), 0),
            func.percentile_cont(0.50).within_group(RequestLog.ttft_ms),
            func.percentile_cont(0.95).within_group(RequestLog.ttft_ms),
            func.percentile_cont(0.99).within_group(RequestLog.ttft_ms),
        )
        if conditions:
            stmt = stmt.where(*conditions)

        async with self._session_factory() as session:
            row = (await session.execute(stmt)).one()

        total_requests = int(row[0] or 0)
        prompt_tokens = int(row[1] or 0)
        completion_tokens = int(row[2] or 0)
        est_cached = int(row[3] or 0)
        eng_cached = int(row[4] or 0)
        total_cost = Decimal(str(row[5] or 0))

        est_ratio = (est_cached / prompt_tokens) if prompt_tokens > 0 else 0.0
        eng_ratio = (eng_cached / prompt_tokens) if prompt_tokens > 0 else 0.0
        savings_per_tok = max(
            0.0, self._default_pricing.input_per_1m - self._default_pricing.cached_input_per_1m
        )
        effective_cached = eng_cached if eng_cached > 0 else est_cached
        savings_usd = Decimal(f"{(effective_cached * savings_per_tok) / 1_000_000.0:.8f}")

        return UsageSummaryResponse(
            total_requests=total_requests,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            estimated_cached_tokens=est_cached,
            engine_cached_tokens=eng_cached,
            estimated_cache_hit_ratio=round(est_ratio, 4),
            engine_cache_hit_ratio=round(eng_ratio, 4),
            estimated_cost_usd=total_cost,
            estimated_savings_usd=savings_usd,
            ttft_p50_ms=float(row[6]) if row[6] is not None else None,
            ttft_p95_ms=float(row[7]) if row[7] is not None else None,
            ttft_p99_ms=float(row[8]) if row[8] is not None else None,
        )

    async def get_cache_reports(
        self,
        *,
        key_id: UUID | None = None,
        session_id: str | None = None,
        from_dt: datetime | None = None,
        to_dt: datetime | None = None,
    ) -> CacheReportsResponse:
        conditions = []
        if key_id is not None:
            conditions.append(RequestLog.api_key_id == key_id)
        if session_id is not None:
            conditions.append(RequestLog.session_id == session_id)
        if from_dt is not None:
            conditions.append(RequestLog.created_at >= from_dt)
        if to_dt is not None:
            conditions.append(RequestLog.created_at <= to_dt)

        mode_stmt = select(
            RequestLog.cache_optimized,
            func.count(RequestLog.id),
            func.coalesce(func.sum(RequestLog.prompt_tokens), 0),
            func.coalesce(func.sum(RequestLog.estimated_cached_tokens), 0),
            func.coalesce(func.sum(RequestLog.engine_cached_tokens), 0),
            func.avg(RequestLog.ttft_ms),
            func.percentile_cont(0.95).within_group(RequestLog.ttft_ms),
        ).group_by(RequestLog.cache_optimized)
        if conditions:
            mode_stmt = mode_stmt.where(*conditions)

        # Aggregate detected patterns across matching diagnostics
        filters = ["TRUE"]
        params: dict[str, Any] = {}
        if key_id is not None:
            filters.append("rl.api_key_id = :key_id")
            params["key_id"] = key_id
        if session_id is not None:
            filters.append("rl.session_id = :session_id")
            params["session_id"] = session_id
        if from_dt is not None:
            filters.append("rl.created_at >= :from_dt")
            params["from_dt"] = from_dt
        if to_dt is not None:
            filters.append("rl.created_at <= :to_dt")
            params["to_dt"] = to_dt

        where_sql = " AND ".join(filters)
        pattern_sql = text(
            f"""
            SELECT
                elem->>'rule_id' AS rule_id,
                COUNT(*) AS occurrences,
                COALESCE(SUM(cd.wasted_prefill_tokens), 0) AS wasted_tokens,
                MAX(elem->>'severity') AS severity,
                MAX(elem->>'suggestion') AS suggestion
            FROM cache_diagnostics cd
            JOIN request_logs rl ON rl.id = cd.request_log_id
            CROSS JOIN LATERAL jsonb_array_elements(cd.detected_patterns) AS elem
            WHERE {where_sql}
            GROUP BY elem->>'rule_id'
            ORDER BY wasted_tokens DESC, occurrences DESC
            """
        )

        async with self._session_factory() as session:
            mode_rows = (await session.execute(mode_stmt)).all()
            pattern_rows = (await session.execute(pattern_sql, params)).all()

        stats_by_mode: dict[bool, OptimizationModeStats] = {}
        total_req = 0
        total_prompt = 0
        total_est = 0
        total_eng = 0

        for row in mode_rows:
            opt = bool(row[0])
            cnt = int(row[1] or 0)
            p_tok = int(row[2] or 0)
            est = int(row[3] or 0)
            eng = int(row[4] or 0)
            total_req += cnt
            total_prompt += p_tok
            total_est += est
            total_eng += eng
            stats_by_mode[opt] = OptimizationModeStats(
                request_count=cnt,
                estimated_cache_hit_ratio=round((est / p_tok) if p_tok > 0 else 0.0, 4),
                engine_cache_hit_ratio=round((eng / p_tok) if p_tok > 0 else 0.0, 4),
                mean_ttft_ms=round(float(row[5]), 2) if row[5] is not None else None,
                p95_ttft_ms=round(float(row[6]), 2) if row[6] is not None else None,
            )

        empty_mode = OptimizationModeStats(
            request_count=0,
            estimated_cache_hit_ratio=0.0,
            engine_cache_hit_ratio=0.0,
        )
        patterns = [
            PatternReportItem(
                rule_id=str(r[0]),
                occurrences=int(r[1]),
                total_wasted_prefill_tokens=int(r[2]),
                severity=str(r[3]) if r[3] is not None else None,
                suggestion=str(r[4]) if r[4] is not None else None,
            )
            for r in pattern_rows
        ]
        return CacheReportsResponse(
            total_analyzed_requests=total_req,
            estimated_cache_hit_ratio=round(
                (total_est / total_prompt) if total_prompt > 0 else 0.0, 4
            ),
            engine_cache_hit_ratio=round(
                (total_eng / total_prompt) if total_prompt > 0 else 0.0, 4
            ),
            patterns=patterns,
            optimization_comparison=OptimizationComparison(
                raw=stats_by_mode.get(False, empty_mode),
                optimized=stats_by_mode.get(True, empty_mode),
            ),
        )

    async def get_session_trajectory(
        self,
        session_id: str,
        *,
        key_id: UUID | None = None,
    ) -> SessionTrajectoryResponse:
        stmt = (
            select(RequestLog, CacheDiagnostic)
            .join(CacheDiagnostic, CacheDiagnostic.request_log_id == RequestLog.id)
            .where(RequestLog.session_id == session_id)
            .order_by(CacheDiagnostic.turn_index.asc(), RequestLog.created_at.asc())
        )
        if key_id is not None:
            stmt = stmt.where(RequestLog.api_key_id == key_id)

        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()

        turns = [
            SessionTurnItem(
                request_id=rl.request_id,
                turn_index=cd.turn_index,
                prompt_tokens=rl.prompt_tokens,
                completion_tokens=rl.completion_tokens,
                estimated_cached_tokens=rl.estimated_cached_tokens,
                engine_cached_tokens=rl.engine_cached_tokens,
                divergence_token_offset=cd.divergence_token_offset,
                wasted_prefill_tokens=cd.wasted_prefill_tokens,
                ttft_ms=rl.ttft_ms,
                cache_optimized=rl.cache_optimized,
                detected_patterns=cd.detected_patterns,
                canonicalization_applied=cd.canonicalization_applied,
                created_at=rl.created_at,
            )
            for rl, cd in rows
        ]
        return SessionTrajectoryResponse(session_id=session_id, turns=turns)

    async def get_usage_timeseries(
        self,
        *,
        bucket: Literal["minute", "hour", "day"] = "hour",
        key_id: UUID | None = None,
        from_dt: datetime | None = None,
        to_dt: datetime | None = None,
    ) -> UsageTimeseriesResponse:
        bucket_col = func.date_trunc(bucket, RequestLog.created_at)
        stmt = (
            select(
                bucket_col.label("bucket_start"),
                func.count(RequestLog.id),
                func.coalesce(func.sum(RequestLog.prompt_tokens), 0),
                func.coalesce(func.sum(RequestLog.completion_tokens), 0),
                func.coalesce(func.sum(RequestLog.estimated_cached_tokens), 0),
                func.coalesce(func.sum(RequestLog.engine_cached_tokens), 0),
                func.avg(RequestLog.ttft_ms),
                func.percentile_cont(0.95).within_group(RequestLog.ttft_ms),
                func.coalesce(func.sum(RequestLog.estimated_cost_usd), 0),
            )
            .group_by(bucket_col)
            .order_by(bucket_col.asc())
        )
        if key_id is not None:
            stmt = stmt.where(RequestLog.api_key_id == key_id)
        if from_dt is not None:
            stmt = stmt.where(RequestLog.created_at >= from_dt)
        if to_dt is not None:
            stmt = stmt.where(RequestLog.created_at <= to_dt)

        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()

        points: list[UsageTimeseriesPoint] = []
        for row in rows:
            p_tok = int(row[2] or 0)
            est = int(row[4] or 0)
            eng = int(row[5] or 0)
            eff_cached = eng if eng > 0 else est
            points.append(
                UsageTimeseriesPoint(
                    bucket_start=row[0],
                    total_requests=int(row[1] or 0),
                    prompt_tokens=p_tok,
                    completion_tokens=int(row[3] or 0),
                    estimated_cached_tokens=est,
                    engine_cached_tokens=eng,
                    cache_hit_ratio=round((eff_cached / p_tok) if p_tok > 0 else 0.0, 4),
                    avg_ttft_ms=round(float(row[6]), 2) if row[6] is not None else None,
                    p95_ttft_ms=round(float(row[7]), 2) if row[7] is not None else None,
                    estimated_cost_usd=Decimal(str(row[8] or 0)),
                )
            )
        return UsageTimeseriesResponse(bucket=bucket, points=points)

    async def list_cache_sessions(
        self,
        *,
        key_id: UUID | None = None,
        limit: int = 50,
    ) -> list[SessionSummaryItem]:
        stmt = (
            select(
                RequestLog.session_id,
                func.count(CacheDiagnostic.id),
                func.max(RequestLog.prompt_tokens),
                func.coalesce(func.sum(CacheDiagnostic.wasted_prefill_tokens), 0),
                func.coalesce(func.sum(RequestLog.prompt_tokens), 0),
                func.coalesce(func.sum(RequestLog.estimated_cached_tokens), 0),
                func.max(case((RequestLog.cache_optimized.is_(True), 1), else_=0)),
                func.max(case((RequestLog.cache_optimized.is_(False), 1), else_=0)),
                func.max(RequestLog.created_at),
            )
            .join(CacheDiagnostic, CacheDiagnostic.request_log_id == RequestLog.id)
            .where(RequestLog.session_id.is_not(None))
            .group_by(RequestLog.session_id)
            .order_by(func.max(RequestLog.created_at).desc())
            .limit(limit)
        )
        if key_id is not None:
            stmt = stmt.where(RequestLog.api_key_id == key_id)

        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()

        return [
            SessionSummaryItem(
                session_id=str(row[0]),
                turn_count=int(row[1] or 0),
                latest_prompt_tokens=int(row[2] or 0),
                total_wasted_prefill_tokens=int(row[3] or 0),
                estimated_cache_hit_ratio=round(
                    (int(row[5] or 0) / int(row[4] or 0)) if int(row[4] or 0) > 0 else 0.0,
                    4,
                ),
                has_optimized_turns=bool(row[6]),
                has_raw_turns=bool(row[7]),
                last_seen_at=row[8],
            )
            for row in rows
        ]
