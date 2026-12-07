"""OpenAI-compatible request, response, usage, and error schemas."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class FunctionCall(BaseModel):
    """Function call payload inside an assistant tool_call."""

    model_config = ConfigDict(extra="allow")

    name: str | None = None
    arguments: str | None = None


class ToolCall(BaseModel):
    """Tool call entry in assistant messages or stream deltas."""

    model_config = ConfigDict(extra="allow")

    id: str | None = None
    type: str = "function"
    index: int | None = None
    function: FunctionCall | None = None


class ChatMessage(BaseModel):
    """OpenAI chat message preserving multimodal content and extra fields."""

    model_config = ConfigDict(extra="allow")

    role: str
    content: str | list[dict[str, Any]] | None = None
    name: str | None = None
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None


class StreamOptions(BaseModel):
    """OpenAI stream_options configuration."""

    model_config = ConfigDict(extra="allow")

    include_usage: bool | None = None


class ChatCompletionRequest(BaseModel):
    """OpenAI /v1/chat/completions request allowing engine-specific extensions."""

    model_config = ConfigDict(extra="allow")

    model: str = Field(min_length=1)
    messages: list[ChatMessage] = Field(min_length=1)
    tools: list[dict[str, Any]] | None = None
    functions: list[dict[str, Any]] | None = None
    stream: bool = False
    stream_options: StreamOptions | None = None
    max_tokens: int | None = Field(default=None, ge=1)
    max_completion_tokens: int | None = Field(default=None, ge=1)
    temperature: float | None = None


class PromptTokensDetails(BaseModel):
    """Detailed prompt token breakdown including KV-cache hits."""

    model_config = ConfigDict(extra="allow")

    cached_tokens: int = 0


class UsageInfo(BaseModel):
    """Token usage payload returned by upstream inference engines."""

    model_config = ConfigDict(extra="allow")

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    prompt_tokens_details: PromptTokensDetails | None = None


class OpenAIErrorDetail(BaseModel):
    """Standard OpenAI error object."""

    message: str
    type: str
    param: str | None = None
    code: str | None = None


class OpenAIErrorResponse(BaseModel):
    """Standard OpenAI error envelope."""

    error: OpenAIErrorDetail


def openai_error_payload(
    message: str,
    err_type: str = "invalid_request_error",
    code: str | None = None,
    param: str | None = None,
) -> dict[str, Any]:
    """Build a JSON-serializable OpenAI-formatted error dictionary."""
    return OpenAIErrorResponse(
        error=OpenAIErrorDetail(
            message=message,
            type=err_type,
            param=param,
            code=code,
        )
    ).model_dump()
