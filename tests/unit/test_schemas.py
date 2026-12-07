"""Tests for OpenAI schema round-trip serialization with engine extensions."""

from app.schemas.openai import ChatCompletionRequest


def test_chat_completion_request_preserves_extra_fields_and_tools() -> None:
    payload = {
        "model": "qwen2.5-7b-instruct",
        "messages": [
            {"role": "system", "content": "You are helpful."},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "search", "arguments": '{"q": "kv cache"}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": '{"hits": 3}'},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "search",
                    "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
                },
            }
        ],
        "stream": True,
        "stream_options": {"include_usage": True},
        "cache_salt": "tenant_abc123",
        "top_k": 40,
    }

    req = ChatCompletionRequest.model_validate(payload)
    dumped = req.model_dump(exclude_none=True)

    assert dumped["cache_salt"] == "tenant_abc123"
    assert dumped["top_k"] == 40
    assert dumped["stream_options"] == {"include_usage": True}
    assert dumped["tools"][0]["function"]["name"] == "search"
    assert dumped["messages"][1]["tool_calls"][0]["id"] == "call_1"
