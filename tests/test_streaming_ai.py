"""Mock-provider contract tests: real SSE chunks, not artificial string splitting."""
import json

import httpx
import pytest

from app.config import Settings
from app.errors import ServiceError
from app.services.ai import ArvanAI


def settings():
    return Settings(_env_file=None, ai_api_key="test-key", ai_base_url="https://ai.example.test/v1")


def provider(events, status=200):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(status, text=events, headers={"content-type": "text/event-stream"})

    client = httpx.Client(transport=httpx.MockTransport(handler), trust_env=False)
    return ArvanAI(settings(), client=client), client, requests


def packet(text=None, finish=None):
    return "data: " + json.dumps({"choices": [{"delta": {"content": text} if text is not None else {}, "finish_reason": finish}]}) + "\n\n"


def test_chat_stream_emits_real_unicode_chunks_and_sends_stream_flag():
    ai, client, requests = provider(packet("سلام ") + packet("[S1]") + packet(finish="stop") + "data: [DONE]\n\n")
    try:
        assert list(ai.chat_stream([{"role": "user", "content": "سلام"}])) == ["سلام ", "[S1]"]
        body = json.loads(requests[0].content)
        assert body["stream"] is True
        assert body["model"] == settings().ai_chat_model
        assert requests[0].headers["accept"] == "text/event-stream"
    finally:
        client.close()


@pytest.mark.parametrize("events, code", [
    (packet("بخشی"), "invalid_ai_response"),
    (packet("متن") + packet(finish="length") + "data: [DONE]\n\n", "ai_response_truncated"),
    ("data: {invalid}\n\n", "invalid_ai_response"),
    (packet(finish="stop") + "data: [DONE]\n\n", "invalid_ai_response"),
])
def test_chat_stream_rejects_incomplete_and_invalid_outputs(events, code):
    ai, client, _ = provider(events)
    try:
        with pytest.raises(ServiceError) as caught:
            list(ai.chat_stream([{"role": "user", "content": "سلام"}]))
        assert caught.value.code == code
    finally:
        client.close()


def test_chat_stream_http_error_is_sanitized():
    ai, client, _ = provider("secret", status=401)
    try:
        with pytest.raises(ServiceError) as caught:
            list(ai.chat_stream([{"role": "user", "content": "test"}]))
        assert caught.value.code == "ai_authentication_failed"
        assert "secret" not in caught.value.message
    finally:
        client.close()


def test_chat_stream_accepts_usage_only_event_after_completion():
    usage = "data: " + json.dumps({
        "id": "abc", "object": "chat.completion.chunk", "choices": [],
        "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
    }) + "\n\n"
    ai, client, _ = provider(packet("سلام") + packet(finish="stop") + usage + "data: [DONE]\n\n")
    try:
        assert list(ai.chat_stream([{"role": "user", "content": "سلام"}])) == ["سلام"]
    finally:
        client.close()


def test_chat_stream_rejects_unrecognized_empty_choices():
    ai, client, _ = provider(packet("سلام") + packet(finish="stop") + 'data: {"choices": []}\n\n' + "data: [DONE]\n\n")
    try:
        with pytest.raises(ServiceError) as caught:
            list(ai.chat_stream([{"role": "user", "content": "سلام"}]))
        assert caught.value.code == "invalid_ai_response"
    finally:
        client.close()
