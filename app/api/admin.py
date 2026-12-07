"""Admin API endpoints for API key management (protected by X-Admin-Key)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from app.auth.dependency import APIKeyCache, require_admin_key
from app.auth.hashing import generate_api_key
from app.db.repositories import APIKeyRepository
from app.schemas.admin import APIKeyCreateRequest, APIKeyCreateResponse, APIKeySummary
from app.schemas.openai import openai_error_payload

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin_key)],
)


def _get_repo(request: Request) -> APIKeyRepository:
    return request.app.state.api_key_repo  # type: ignore[no-any-return]


@router.post("/keys", response_model=APIKeyCreateResponse, status_code=201)
async def create_api_key(
    request: Request,
    payload: APIKeyCreateRequest,
) -> APIKeyCreateResponse:
    """Create a new API key and return its plaintext secret once."""
    plaintext, key_prefix, key_hash = generate_api_key()
    repo = _get_repo(request)
    created = await repo.create_key(
        name=payload.name,
        key_prefix=key_prefix,
        key_hash=key_hash,
        rate_limit_tpm=payload.rate_limit_tpm,
        rate_limit_rpm=payload.rate_limit_rpm,
        burst_tokens=payload.burst_tokens,
    )
    return APIKeyCreateResponse(
        id=created.id,
        name=created.name,
        key_prefix=created.key_prefix,
        api_key=plaintext,
        rate_limit_tpm=created.rate_limit_tpm,
        rate_limit_rpm=created.rate_limit_rpm,
        burst_tokens=created.burst_tokens,
        is_active=created.is_active,
        created_at=created.created_at,
    )


@router.get("/keys", response_model=list[APIKeySummary])
async def list_api_keys(request: Request) -> list[APIKeySummary]:
    """List API keys without revealing secrets or hashes."""
    repo = _get_repo(request)
    keys = await repo.list_keys()
    return [
        APIKeySummary(
            id=k.id,
            name=k.name,
            key_prefix=k.key_prefix,
            rate_limit_tpm=k.rate_limit_tpm,
            rate_limit_rpm=k.rate_limit_rpm,
            burst_tokens=k.burst_tokens,
            is_active=k.is_active,
            created_at=k.created_at,
            revoked_at=k.revoked_at,
        )
        for k in keys
    ]


@router.delete("/keys/{key_id}", response_model=APIKeySummary)
async def revoke_api_key(request: Request, key_id: UUID) -> APIKeySummary:
    """Soft-revoke an API key and evict it from the auth cache immediately."""
    repo = _get_repo(request)
    revoked = await repo.revoke_key(key_id)
    if revoked is None:
        raise HTTPException(
            status_code=404,
            detail=openai_error_payload("API key not found.", err_type="not_found_error"),
        )
    cache: APIKeyCache = request.app.state.api_key_cache
    cache.invalidate(revoked.key_hash)
    return APIKeySummary(
        id=revoked.id,
        name=revoked.name,
        key_prefix=revoked.key_prefix,
        rate_limit_tpm=revoked.rate_limit_tpm,
        rate_limit_rpm=revoked.rate_limit_rpm,
        burst_tokens=revoked.burst_tokens,
        is_active=revoked.is_active,
        created_at=revoked.created_at,
        revoked_at=revoked.revoked_at,
    )
