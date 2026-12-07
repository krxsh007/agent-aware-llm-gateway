"""Database repositories for API key lifecycle and telemetry queries."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import APIKey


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
