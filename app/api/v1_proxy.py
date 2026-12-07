"""OpenAI-compatible /v1 proxy endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from app.auth.dependency import require_api_key
from app.proxy.service import ProxyService
from app.schemas.internal import AuthenticatedKey
from app.schemas.openai import ChatCompletionRequest

router = APIRouter(prefix="/v1", tags=["proxy"])


def _get_proxy_service(request: Request) -> ProxyService:
    return request.app.state.proxy_service  # type: ignore[no-any-return]


@router.get("/models")
async def list_models(
    request: Request,
    _api_key: Annotated[AuthenticatedKey, Depends(require_api_key)],
) -> Response:
    """Aggregate available models from configured upstreams."""
    return await _get_proxy_service(request).list_models()


@router.post("/chat/completions")
async def chat_completions(
    request: Request,
    body: ChatCompletionRequest,
    api_key: Annotated[AuthenticatedKey, Depends(require_api_key)],
) -> Response:
    """Proxy chat completions in streaming or non-streaming mode."""
    return await _get_proxy_service(request).chat_completions(request, body, api_key)
