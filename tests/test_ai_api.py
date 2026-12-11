"""Verify AI endpoint authentication, validation and service/session wiring."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings, get_settings
from app.database import get_read_session, get_session
from app.errors import ServiceError
from app.main import app
from app.schemas import ChunkingResponse
from app.schemas_ai import AskResponse, EmbeddingResponse, SearchResponse


@dataclass
class Harness:
    client: TestClient
    settings: Settings
    write_session: object
    read_session: object

    @property
    def headers(self):
        return {"X-API-Key": "local-test-key"}


@pytest.fixture
def harness(monkeypatch) -> Iterator[Harness]:
    settings = Settings(
        _env_file=None, api_key="local-test-key", ai_api_key="provider-test-key", auto_init_db=False
    )
    write_session, read_session = object(), object()
    overrides = app.dependency_overrides.copy()

    def unexpected_service(*args, **kwargs):
        pytest.fail("The request reached a service that this test did not authorize.")

    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session] = lambda: write_session
    app.dependency_overrides[get_read_session] = lambda: read_session
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    for service in ("process_document", "embed_document", "semantic_search", "ask_question"):
        monkeypatch.setattr(f"app.main.{service}", unexpected_service)
    try:
        with TestClient(app) as client:
            yield Harness(client, settings, write_session, read_session)
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(overrides)


def chunking_response(document_id, generation):
    return ChunkingResponse(
        status="completed", document_id=document_id, generation=generation,
        source_sha256="a" * 64, pipeline_fingerprint="b" * 64, document_title="راهنما",
        tokenizer="test", options={}, parent_count=1, child_count=2, warnings=[],
        updated_at=datetime.now(UTC),
    )


def embedding_response(document_id, generation):
    return EmbeddingResponse(
        status="completed", document_id=document_id, generation=generation,
        embedding_model="Embedding-3-Large", namespace="c" * 64,
        dimensions=3072, embedded_count=2, reused_count=0, total_count=2,
    )


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/documents/7/index", {}),
        ("/documents/7/embed", {}),
        ("/search", {"query": "مرخصی"}),
        ("/ask", {"question": "مرخصی"}),
    ],
)
@pytest.mark.parametrize("provided_key", [None, "provider-test-key"])
def test_ai_endpoints_require_the_local_api_key(harness, path, payload, provided_key):
    # The upstream provider credential is distinct from this application's API key.
    headers = {} if provided_key is None else {"X-API-Key": provided_key}
    response = harness.client.post(path, json=payload, headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert "provider-test-key" not in response.text


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/documents/0/index", {}),
        ("/documents/7/index", {"child_tokens": 127}),
        ("/documents/7/embed", {"unknown": True}),
        ("/search", {"query": "   "}),
        ("/search", {"query": "مرخصی", "top_k": 31}),
        ("/search", {"query": "مرخصی", "document_ids": []}),
        ("/ask", {"question": "مرخصی", "min_score": 1.1}),
        ("/ask", {"question": "مرخصی", "document_ids": [0]}),
    ],
)
def test_invalid_ai_requests_do_not_reach_services(harness, path, payload):
    response = harness.client.post(path, json=payload, headers=harness.headers)
    assert response.status_code == 422


@pytest.mark.parametrize("payload", [None, {"force": True}])
def test_embed_uses_write_session_and_optional_body(harness, monkeypatch, payload):
    calls = []
    generation = uuid4()

    def embed(session, document_id, request, settings):
        assert session is harness.write_session
        assert settings is harness.settings
        calls.append((document_id, request.force))
        return embedding_response(document_id, generation)

    monkeypatch.setattr("app.main.embed_document", embed)
    kwargs = {} if payload is None else {"json": payload}
    response = harness.client.post("/documents/7/embed", headers=harness.headers, **kwargs)
    assert response.status_code == 200
    assert calls == [(7, bool(payload))]
    assert response.json()["dimensions"] == 3072
    assert response.json()["generation"] == str(generation)


@pytest.mark.parametrize(
    ("payload", "chunk_force", "embedding_force"),
    [
        (None, False, False),
        ({"force": True}, True, False),
        (
            {"force_embeddings": True, "child_tokens": 256, "parent_tokens": 1024, "overlap_tokens": 24},
            False,
            True,
        ),
    ],
)
def test_index_chunks_then_embeds_with_independent_force_controls(
    harness, monkeypatch, payload, chunk_force, embedding_force
):
    stages = []
    generation = uuid4()

    def process(session, document_id, request, settings):
        assert session is harness.write_session
        assert settings is harness.settings
        assert document_id == 7
        assert request.force is chunk_force
        for field in ("child_tokens", "parent_tokens", "overlap_tokens"):
            assert getattr(request, field) == (payload or {}).get(field)
        stages.append("chunk")
        return chunking_response(document_id, generation)

    def embed(session, document_id, request, settings, *, expected_generation):
        assert session is harness.write_session
        assert settings is harness.settings
        assert expected_generation == generation
        assert request.force is embedding_force
        assert stages == ["chunk"]
        stages.append("embed")
        return embedding_response(document_id, generation)

    monkeypatch.setattr("app.main.process_document", process)
    monkeypatch.setattr("app.main.embed_document", embed)
    kwargs = {} if payload is None else {"json": payload}
    response = harness.client.post("/documents/7/index", headers=harness.headers, **kwargs)
    assert response.status_code == 200, response.text
    assert stages == ["chunk", "embed"]
    assert response.json()["chunking"]["generation"] == str(generation)
    assert response.json()["embeddings"]["generation"] == str(generation)


def test_index_rejects_missing_provider_key_before_chunking(harness):
    harness.settings.ai_api_key = SecretStr("")
    response = harness.client.post("/documents/7/index", headers=harness.headers)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "ai_not_configured"


def test_failed_chunk_stage_stops_indexing_and_preserves_service_error(harness, monkeypatch):
    def fail(*args):
        raise ServiceError("source_not_found", "The source file does not exist.", 404)

    monkeypatch.setattr("app.main.process_document", fail)
    response = harness.client.post("/documents/7/index", headers=harness.headers)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "source_not_found"


def test_index_reports_concurrent_generation_change_as_conflict(harness, monkeypatch):
    generation = uuid4()
    monkeypatch.setattr(
        "app.main.process_document", lambda *args: chunking_response(7, generation)
    )

    def embed(session, document_id, request, settings, *, expected_generation):
        assert expected_generation == generation
        raise ServiceError(
            "document_changed",
            "The document changed between chunking and embedding. Retry indexing.",
            409,
        )

    monkeypatch.setattr("app.main.embed_document", embed)
    response = harness.client.post("/documents/7/index", headers=harness.headers)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "document_changed"
    assert "embeddings" not in response.json()


def test_search_forwards_normalized_request_to_read_snapshot_session(harness, monkeypatch):
    calls = []

    def search(session, request, settings):
        assert session is harness.read_session
        assert settings is harness.settings
        calls.append(request.model_dump())
        return SearchResponse(
            query=request.query, embedding_model=settings.ai_embedding_model,
            namespace="d" * 64, total=0, items=[],
        )

    monkeypatch.setattr("app.main.semantic_search", search)
    response = harness.client.post(
        "/search",
        json={"query": "  مرخصی  ", "top_k": 3, "document_ids": [7, 9], "min_score": 0.4, "include_parent": False},
        headers=harness.headers,
    )
    assert response.status_code == 200
    assert calls == [{"query": "مرخصی", "top_k": 3, "document_ids": [7, 9], "min_score": 0.4, "include_parent": False}]
    assert response.json()["query"] == "مرخصی"


def test_ask_forwards_normalized_question_to_read_snapshot_session(harness, monkeypatch):
    calls = []

    def ask(session, request, settings):
        assert session is harness.read_session
        assert settings is harness.settings
        calls.append(request.model_dump())
        return AskResponse(
            status="no_context", answer="اطلاعات کافی پیدا نشد.",
            embedding_model=settings.ai_embedding_model, chat_model=settings.ai_chat_model,
            sources=[], warnings=[],
        )

    monkeypatch.setattr("app.main.ask_question", ask)
    response = harness.client.post(
        "/ask", json={"question": "  مرخصی؟  ", "top_k": 2, "document_ids": [7], "min_score": 0.3},
        headers=harness.headers,
    )
    assert response.status_code == 200
    assert calls == [{"question": "مرخصی؟", "top_k": 2, "document_ids": [7], "min_score": 0.3}]
    assert response.json()["status"] == "no_context"
    assert response.json()["chat_model"] == harness.settings.ai_chat_model
    assert "provider-test-key" not in response.text
