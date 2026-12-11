"""Validate the AI boundary using synthetic responses; never call a live provider."""

import json

import httpx
import pytest

from app.config import Settings
from app.errors import ServiceError
from app.services import ai
from app.services.ai import ArvanAI, embedding_namespace

TEST_KEY = "synthetic-test-api-key"


def configured(**options):
    values = {
        "ai_api_key": TEST_KEY,
        "ai_base_url": "https://ai.example.test/v1",
        "ai_embedding_model": "test-embedding-model",
        "ai_chat_model": "test-chat-model",
        "ai_chat_max_tokens": 512,
    }
    values.update(options)
    return Settings(_env_file=None, **values)


@pytest.fixture
def client_factory():
    clients = []

    def create(handler, **options):
        client = httpx.Client(
            transport=httpx.MockTransport(handler),
            trust_env=False,
            follow_redirects=options.pop("follow_redirects", False),
        )
        clients.append(client)
        return ArvanAI(configured(**options), client=client), client

    yield create
    for client in clients:
        client.close()


def embedding_payload(*vectors):
    return {"data": [{"index": index, "embedding": vector} for index, vector in enumerate(vectors)]}


def test_embeddings_use_configured_endpoint_key_model_and_provider_indices(client_factory):
    captured = []

    def handle(request):
        captured.append(request)
        return httpx.Response(
            200,
            json={"data": [{"index": 1, "embedding": [0, 1]}, {"index": 0, "embedding": [1, 0]}]},
        )

    provider, _ = client_factory(handle, ai_base_url="https://ai.example.test/v1/")
    with provider:
        assert provider.embed(["  متن اول  ", "متن دوم"]) == [[1.0, 0.0], [0.0, 1.0]]
    assert str(captured[0].url) == "https://ai.example.test/v1/embeddings"
    assert captured[0].headers["authorization"] == f"Bearer {TEST_KEY}"
    assert json.loads(captured[0].content) == {
        "model": "test-embedding-model",
        "input": ["  متن اول  ", "متن دوم"],
    }


def test_namespace_canonicalizes_base_url_and_excludes_api_key():
    first = embedding_namespace(configured())
    assert len(first) == 64
    assert first == embedding_namespace(configured(ai_api_key="another-test-key"))
    assert first == embedding_namespace(configured(ai_base_url="https://AI.EXAMPLE.TEST:443/v1/"))
    assert first != embedding_namespace(configured(ai_embedding_model="another-model"))
    assert first != embedding_namespace(configured(ai_base_url="https://other.example.test/v1"))


def test_empty_embedding_batch_does_not_make_a_request(client_factory):
    provider, _ = client_factory(lambda request: pytest.fail("No request expected"))
    assert provider.embed([]) == []


@pytest.mark.parametrize("texts", [[""], ["   "], [1], [True], "a single string"])
def test_invalid_embedding_input_is_rejected_without_network(client_factory, texts):
    provider, _ = client_factory(lambda request: pytest.fail("No request expected"))
    with pytest.raises(ServiceError) as error:
        provider.embed(texts)
    assert error.value.code == "invalid_ai_input"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"data": None},
        {"data": []},
        {"data": [None]},
        {"data": [{"embedding": [1.0]}]},
        {"data": [{"index": True, "embedding": [1.0]}]},
        {"data": [{"index": "0", "embedding": [1.0]}]},
        {"data": [{"index": -1, "embedding": [1.0]}]},
        {"data": [{"index": 1, "embedding": [1.0]}]},
        embedding_payload([]),
        embedding_payload("encoded-vector"),
        embedding_payload([True, 1]),
        embedding_payload(["0.1", 1]),
        embedding_payload([0, 0]),
        embedding_payload([1e-300, -1e-300]),
        embedding_payload([1e100]),
        embedding_payload([float("nan")]),
        embedding_payload([float("inf")]),
        embedding_payload([1.0] * 16001),
    ],
    ids=[
        "missing-data",
        "null-data",
        "wrong-count",
        "invalid-entry",
        "missing-index",
        "bool-index",
        "string-index",
        "negative-index",
        "out-of-range-index",
        "empty-vector",
        "string-vector",
        "bool-component",
        "string-component",
        "zero-vector",
        "float32-underflow",
        "float32-overflow",
        "nan",
        "infinity",
        "too-many-dimensions",
    ],
)
def test_malformed_embeddings_are_rejected(client_factory, payload):
    # json.dumps intentionally retains NaN/Infinity for malformed-provider cases.
    provider, _ = client_factory(lambda request: httpx.Response(200, content=json.dumps(payload)))
    with pytest.raises(ServiceError) as error:
        provider.embed(["test text"])
    assert error.value.code == "invalid_ai_response"
    assert error.value.status_code == 502


@pytest.mark.parametrize(
    "rows",
    [
        [{"index": 0, "embedding": [1, 0]}, {"index": 0, "embedding": [0, 1]}],
        [{"index": 0, "embedding": [1, 0]}, {"index": 1, "embedding": [1]}],
    ],
)
def test_duplicate_indices_and_mixed_dimensions_are_rejected(client_factory, rows):
    provider, _ = client_factory(lambda request: httpx.Response(200, json={"data": rows}))
    with pytest.raises(ServiceError) as error:
        provider.embed(["first", "second"])
    assert error.value.code == "invalid_ai_response"


@pytest.mark.parametrize(
    ("status", "code", "public_status"),
    [
        (401, "ai_authentication_failed", 502),
        (403, "ai_authentication_failed", 502),
        (429, "ai_rate_limited", 429),
        (408, "ai_timeout", 504),
        (504, "ai_timeout", 504),
        (500, "ai_unavailable", 502),
        (503, "ai_unavailable", 502),
        (400, "ai_request_rejected", 502),
        (404, "ai_request_rejected", 502),
        (422, "ai_request_rejected", 502),
    ],
)
def test_provider_errors_are_mapped_without_exposing_provider_body(
    client_factory, status, code, public_status, caplog
):
    secret_body = f"internal provider message with {TEST_KEY} and private document text"
    provider, _ = client_factory(lambda request: httpx.Response(status, text=secret_body))
    with pytest.raises(ServiceError) as error:
        provider.embed(["private document text"])
    assert error.value.code == code
    assert error.value.status_code == public_status
    assert TEST_KEY not in str(error.value)
    assert "private document text" not in str(error.value)
    assert TEST_KEY not in caplog.text


def test_redirect_does_not_forward_credentials_even_with_redirecting_borrowed_client(
    client_factory,
):
    captured = []

    def handle(request):
        captured.append(request)
        return httpx.Response(307, headers={"Location": "https://other.example.test/steal"})

    provider, _ = client_factory(handle, follow_redirects=True)
    with pytest.raises(ServiceError) as error:
        provider.embed(["test text"])
    assert error.value.code == "ai_unavailable"
    assert len(captured) == 1
    assert captured[0].url.host == "ai.example.test"


@pytest.mark.parametrize(
    ("exception", "code", "status"),
    [(httpx.ReadTimeout, "ai_timeout", 504), (httpx.ConnectError, "ai_unavailable", 502)],
)
def test_transport_errors_are_sanitized(client_factory, exception, code, status):
    def handle(request):
        raise exception(f"diagnostic accidentally containing {TEST_KEY}", request=request)

    provider, _ = client_factory(handle)
    with pytest.raises(ServiceError) as error:
        provider.embed(["test text"])
    assert error.value.code == code
    assert error.value.status_code == status
    assert TEST_KEY not in str(error.value)
    assert error.value.__suppress_context__


@pytest.mark.parametrize("raw", [b"not json", b"[]", b"null"])
def test_non_object_and_invalid_json_responses_are_rejected(client_factory, raw):
    provider, _ = client_factory(lambda request: httpx.Response(200, content=raw))
    with pytest.raises(ServiceError) as error:
        provider.embed(["test text"])
    assert error.value.code == "invalid_ai_response"


def test_missing_api_key_fails_before_client_creation():
    with pytest.raises(ServiceError) as error:
        ArvanAI(configured(ai_api_key=""))
    assert error.value.code == "ai_not_configured"


def test_chat_request_uses_configured_model_and_limit(client_factory):
    captured = []

    def handle(request):
        captured.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"finish_reason": "stop", "message": {"content": " پاسخ [S1] "}}]},
        )

    provider, _ = client_factory(handle)
    messages = [
        {"role": "system", "content": "Use supplied evidence."},
        {"role": "user", "content": "سؤال"},
    ]
    assert provider.chat(messages) == "پاسخ [S1]"
    assert str(captured[0].url) == "https://ai.example.test/v1/chat/completions"
    assert json.loads(captured[0].content) == {
        "model": "test-chat-model",
        "messages": messages,
        "temperature": 0,
        "max_tokens": 512,
    }


def test_truncated_chat_answer_is_not_returned_as_complete(client_factory):
    provider, _ = client_factory(
        lambda request: httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "length", "message": {"content": "unfinished answer"}}
                ]
            },
        )
    )
    with pytest.raises(ServiceError) as error:
        provider.chat([{"role": "user", "content": "question"}])
    assert error.value.code == "ai_response_truncated"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"choices": []},
        {"choices": [None]},
        {"choices": [{"finish_reason": "tool_calls", "message": {"content": "text"}}]},
        {"choices": [{"finish_reason": "content_filter", "message": {"content": "text"}}]},
        {"choices": [{"message": None}]},
        {"choices": [{"message": {"content": "   "}}]},
        {"choices": [{"message": {"content": None}}]},
        {"choices": [{"message": {"content": ["not plain text"]}}]},
    ],
)
def test_invalid_chat_responses_are_rejected(client_factory, payload):
    provider, _ = client_factory(lambda request: httpx.Response(200, json=payload))
    with pytest.raises(ServiceError) as error:
        provider.chat([{"role": "user", "content": "question"}])
    assert error.value.code == "invalid_ai_response"


def test_context_manager_keeps_borrowed_client_open(client_factory):
    provider, client = client_factory(
        lambda request: httpx.Response(200, json=embedding_payload([1, 0]))
    )
    with provider:
        provider.embed(["test text"])
    assert not client.is_closed


def test_context_manager_closes_its_owned_client(monkeypatch):
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=embedding_payload([1, 0]))
        ),
        trust_env=False,
    )
    monkeypatch.setattr(ai.httpx, "Client", lambda **kwargs: client)
    with ArvanAI(configured()) as provider:
        provider.embed(["test text"])
    assert client.is_closed
