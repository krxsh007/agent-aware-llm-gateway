"""FastAPI dependencies for API key and Admin key authentication."""

from __future__ import annotations

import time

import structlog
from fastapi import HTTPException, Request

from app.auth.hashing import constant_time_equals, hash_api_key
from app.db.repositories import APIKeyRepository
from app.schemas.internal import AuthenticatedKey
from app.schemas.openai import openai_error_payload


class APIKeyCache:
    """Short-TTL in-memory cache mapping SHA-256 key hashes to key metadata."""

    def __init__(self, ttl_sec: int = 30) -> None:
        self._ttl_sec = ttl_sec
        self._entries: dict[str, tuple[AuthenticatedKey, float]] = {}

    def get(self, key_hash: str) -> AuthenticatedKey | None:
        if self._ttl_sec <= 0:
            return None
        entry = self._entries.get(key_hash)
        if entry is None:
            return None
        key_obj, expires_at = entry
        if time.monotonic() >= expires_at:
            self._entries.pop(key_hash, None)
            return None
        return key_obj

    def set(self, key_hash: str, key_obj: AuthenticatedKey) -> None:
        if self._ttl_sec <= 0:
            return
        self._entries[key_hash] = (key_obj, time.monotonic() + self._ttl_sec)

    def invalidate(self, key_hash: str) -> None:
        self._entries.pop(key_hash, None)

    def clear(self) -> None:
        self._entries.clear()


def _unauthorized(message: str) -> HTTPException:
    return HTTPException(
        status_code=401,
        detail=openai_error_payload(
            message, err_type="authentication_error", code="invalid_api_key"
        ),
    )


async def require_api_key(request: Request) -> AuthenticatedKey:
    """Validate Authorization: Bearer <key> against cache and PostgreSQL."""
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise _unauthorized("Missing or malformed Authorization Bearer token.")

    plaintext = auth_header[7:].strip()
    if not plaintext:
        raise _unauthorized("Empty API key provided.")

    key_hash = hash_api_key(plaintext)
    cache: APIKeyCache = request.app.state.api_key_cache
    cached = cache.get(key_hash)
    if cached is not None:
        structlog.contextvars.bind_contextvars(api_key_prefix=cached.key_prefix)
        return cached

    repo: APIKeyRepository = request.app.state.api_key_repo
    record = await repo.get_active_by_hash(key_hash)
    if record is None or not constant_time_equals(key_hash, record.key_hash):
        raise _unauthorized("Invalid or revoked API key.")

    auth_key = AuthenticatedKey(
        id=record.id,
        name=record.name,
        key_prefix=record.key_prefix,
        rate_limit_tpm=record.rate_limit_tpm,
        rate_limit_rpm=record.rate_limit_rpm,
        burst_tokens=record.burst_tokens,
    )
    cache.set(key_hash, auth_key)
    structlog.contextvars.bind_contextvars(api_key_prefix=auth_key.key_prefix)
    return auth_key


async def require_admin_key(request: Request) -> None:
    """Validate X-Admin-Key header using constant-time comparison."""
    provided = request.headers.get("X-Admin-Key")
    if not provided:
        raise HTTPException(
            status_code=401,
            detail=openai_error_payload(
                "Missing X-Admin-Key header.",
                err_type="authentication_error",
                code="missing_admin_key",
            ),
        )
    expected = request.app.state.settings.admin_key.get_secret_value()
    if not constant_time_equals(provided, expected):
        raise HTTPException(
            status_code=403,
            detail=openai_error_payload(
                "Invalid admin key.",
                err_type="permission_error",
                code="invalid_admin_key",
            ),
        )
