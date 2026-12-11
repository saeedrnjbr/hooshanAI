"""Exercise embedding persistence without a network or PostgreSQL server.

SQLite verifies transactional application behavior and pgvector's bind/result
conversion. PostgreSQL vector operators and locking are covered separately.
"""

import json
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.ext.compiler import compiles, deregister
from sqlmodel import Session, SQLModel, create_engine, delete, select

from app.config import Settings
from app.errors import ServiceError
from app.models import ChunkEmbedding, ChunkingState, Document, DocumentChunk
from app.schemas_ai import EmbeddingRequest
from app.services import embeddings


@dataclass
class Harness:
    engine: Engine
    settings: Settings
    child_ids: list[UUID]
    generation: UUID


@pytest.fixture
def harness():
    @compiles(JSONB, "sqlite")
    def compile_jsonb_for_sqlite(type_, compiler, **kwargs):
        return "JSON"

    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def configure_sqlite(connection, connection_record):
        connection.execute("PRAGMA foreign_keys = ON")
        # A test-only equivalent when the PostgreSQL model checks vector length.
        connection.create_function("vector_dims", 1, lambda value: len(json.loads(value)))

    settings = Settings(
        _env_file=None,
        auto_init_db=False,
        ai_api_key="test-key-not-a-real-credential",
        ai_base_url="https://gateway.example.test/v1",
        ai_embedding_model="test-embedding-model",
        ai_embedding_batch_size=2,
    )
    generation = uuid4()
    parent_id = uuid4()
    child_ids = [uuid4() for _ in range(3)]
    try:
        SQLModel.metadata.create_all(
            engine,
            tables=[
                Document.__table__,
                ChunkingState.__table__,
                DocumentChunk.__table__,
                ChunkEmbedding.__table__,
            ],
        )
        with Session(engine) as session, session.begin():
            session.add(Document(id=1, storage_path="a" * 64))
            session.flush()
            session.add(
                ChunkingState(
                    document_id=1,
                    generation=generation,
                    source_sha256="a" * 64,
                    pipeline_fingerprint="b" * 64,
                    document_title="Policy",
                    tokenizer="test",
                    options={},
                    parent_count=1,
                    child_count=3,
                    warnings=[],
                )
            )
            session.add(
                DocumentChunk(
                    id=parent_id,
                    document_id=1,
                    generation=generation,
                    level="parent",
                    ordinal=0,
                    kind="text",
                    content="Parent context",
                    embedding_text="Parent must never be embedded",
                    token_count=5,
                    content_hash="c" * 64,
                    section_path=["Policy"],
                    source_spans=[],
                    attributes={},
                )
            )
            session.flush()
            for ordinal, chunk_id in enumerate(child_ids):
                session.add(
                    DocumentChunk(
                        id=chunk_id,
                        document_id=1,
                        generation=generation,
                        parent_id=parent_id,
                        level="child",
                        ordinal=ordinal,
                        kind="text",
                        content=f"Body {ordinal}",
                        embedding_text=f"Document: Policy\nSection: Rules\n\nBody {ordinal}",
                        token_count=12,
                        content_hash="d" * 64,
                        section_path=["Rules"],
                        source_spans=[],
                        attributes={},
                    )
                )
        yield Harness(engine, settings, child_ids, generation)
    finally:
        engine.dispose()
        deregister(JSONB)


def install_provider(monkeypatch, *, fail_batch=None, vector_factory=None):
    calls = []

    class Provider:
        def __init__(self, settings):
            self.settings = settings

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def embed(self, texts):
            calls.append(texts)
            if fail_batch == len(calls):
                raise ServiceError("ai_unavailable", "Injected provider outage", 502)
            if vector_factory is not None:
                return [vector_factory(text, len(calls)) for text in texts]
            return [[float(len(text)), 1.0, 2.0] for text in texts]

    monkeypatch.setattr(embeddings, "ArvanAI", Provider)
    return calls


def run_embedding(harness, *, force=False, settings=None):
    with Session(harness.engine, expire_on_commit=False) as session:
        return embeddings.embed_document(
            session,
            1,
            EmbeddingRequest(force=force),
            settings or harness.settings,
        )


def snapshot(harness):
    with Session(harness.engine) as session:
        rows = session.exec(
            select(ChunkEmbedding).order_by(ChunkEmbedding.namespace, ChunkEmbedding.chunk_id)
        ).all()
        return [
            (
                row.chunk_id,
                row.namespace,
                row.generation,
                row.dimensions,
                row.embedding_text_hash,
                tuple(float(value) for value in row.embedding),
                row.created_at,
            )
            for row in rows
        ]


def test_batches_only_children_and_reuses_identical_embeddings(harness, monkeypatch):
    calls = install_provider(monkeypatch)
    first = run_embedding(harness)
    assert first.status == "completed"
    assert first.embedded_count == first.total_count == 3
    assert first.reused_count == 0
    assert first.dimensions == 3
    assert [len(batch) for batch in calls] == [2, 1]
    assert all(text.startswith("Document: Policy\nSection:") for batch in calls for text in batch)
    assert not any("Parent must never" in text for batch in calls for text in batch)
    old = snapshot(harness)
    assert len(old) == 3
    assert {row[0] for row in old} == set(harness.child_ids)

    def unexpected_provider(settings):
        pytest.fail("Cached embeddings should not contact the provider.")

    monkeypatch.setattr(embeddings, "ArvanAI", unexpected_provider)
    repeated = run_embedding(harness)
    assert repeated.status == "unchanged"
    assert repeated.embedded_count == 0
    assert repeated.reused_count == repeated.total_count == 3
    assert snapshot(harness) == old


def test_context_change_reembeds_only_changed_input_even_when_body_hash_is_equal(
    harness, monkeypatch
):
    install_provider(monkeypatch)
    run_embedding(harness)
    original = {row[0]: row for row in snapshot(harness)}
    with Session(harness.engine) as session, session.begin():
        chunk = session.get(DocumentChunk, harness.child_ids[1])
        chunk.embedding_text = "Document: Renamed policy\nSection: Rules\n\nBody 1"
        session.add(chunk)
    calls = install_provider(monkeypatch)
    updated = run_embedding(harness)
    assert updated.embedded_count == 1
    assert updated.reused_count == 2
    assert len(calls) == 1 and len(calls[0]) == 1
    assert "Renamed policy" in calls[0][0]
    final = {row[0]: row for row in snapshot(harness)}
    assert final[harness.child_ids[1]][4] != original[harness.child_ids[1]][4]
    for chunk_id in (harness.child_ids[0], harness.child_ids[2]):
        assert final[chunk_id] == original[chunk_id]


def test_forced_provider_failure_keeps_previous_vectors_and_allows_retry(harness, monkeypatch):
    install_provider(monkeypatch)
    run_embedding(harness)
    original = snapshot(harness)
    calls = install_provider(monkeypatch, fail_batch=2)
    with pytest.raises(ServiceError) as caught:
        run_embedding(harness, force=True)
    assert caught.value.code == "ai_unavailable"
    assert len(calls) == 2
    assert snapshot(harness) == original

    install_provider(monkeypatch, vector_factory=lambda text, batch: [3.0, 2.0, 1.0])
    retried = run_embedding(harness, force=True)
    assert retried.embedded_count == 3
    assert retried.reused_count == 0
    assert all(row[5] == (3.0, 2.0, 1.0) for row in snapshot(harness))


def test_inconsistent_batch_dimensions_leave_no_partial_index(harness, monkeypatch):
    install_provider(monkeypatch, vector_factory=lambda text, batch: [1.0] * (batch + 1))
    with pytest.raises(ServiceError) as caught:
        run_embedding(harness)
    assert caught.value.code == "embedding_dimension_mismatch"
    assert snapshot(harness) == []


def test_stale_index_generation_rejects_before_provider_and_preserves_current_vectors(
    harness, monkeypatch
):
    install_provider(monkeypatch)
    run_embedding(harness)
    original = snapshot(harness)

    def unexpected_provider(settings):
        pytest.fail("A stale indexing request must not call or construct the AI provider.")

    monkeypatch.setattr(embeddings, "ArvanAI", unexpected_provider)
    with Session(harness.engine) as session, pytest.raises(ServiceError) as caught:
        embeddings.embed_document(
            session,
            1,
            EmbeddingRequest(force=True),
            harness.settings,
            expected_generation=uuid4(),
        )
    assert caught.value.code == "document_changed"
    assert caught.value.status_code == 409
    assert snapshot(harness) == original


def test_new_model_namespace_preserves_previous_model_embeddings(harness, monkeypatch):
    install_provider(monkeypatch)
    first = run_embedding(harness)
    original = snapshot(harness)
    settings = harness.settings.model_copy(update={"ai_embedding_model": "another-model"})
    second = run_embedding(harness, settings=settings)
    assert second.namespace != first.namespace
    assert second.embedded_count == 3
    final = snapshot(harness)
    assert len(final) == 6
    assert [row for row in final if row[1] == first.namespace] == original


def test_deleting_chunks_cascades_embeddings_in_every_namespace(harness, monkeypatch):
    install_provider(monkeypatch)
    run_embedding(harness)
    run_embedding(
        harness,
        settings=harness.settings.model_copy(update={"ai_embedding_model": "another-model"}),
    )
    assert len(snapshot(harness)) == 6
    with Session(harness.engine) as session, session.begin():
        session.exec(delete(DocumentChunk).where(DocumentChunk.document_id == 1))
    assert snapshot(harness) == []


@pytest.mark.parametrize("bad_vector", [[1e100], [1e-100], [0.0, 0.0]])
def test_unusable_float32_vector_does_not_create_index(harness, monkeypatch, bad_vector):
    install_provider(monkeypatch, vector_factory=lambda text, batch: bad_vector)
    with pytest.raises(ServiceError) as caught:
        run_embedding(harness)
    assert caught.value.code == "invalid_embedding"
    assert snapshot(harness) == []


@pytest.mark.parametrize(
    ("document_id", "expected_code"),
    [(999, "document_not_found"), (2, "document_not_processed"), (3, "empty_document")],
)
def test_missing_or_unprocessed_documents_do_not_call_provider(
    harness, monkeypatch, document_id, expected_code
):
    with Session(harness.engine) as session, session.begin():
        for value in (2, 3):
            session.add(Document(id=value, storage_path="a" * 64))
        session.flush()
        session.add(
            ChunkingState(
                document_id=3,
                generation=uuid4(),
                source_sha256="a" * 64,
                pipeline_fingerprint="b" * 64,
                document_title="Empty",
                tokenizer="test",
                options={},
                parent_count=0,
                child_count=0,
                warnings=[],
            )
        )

    def unexpected_provider(settings):
        pytest.fail("An unavailable document must not be sent to a provider.")

    monkeypatch.setattr(embeddings, "ArvanAI", unexpected_provider)
    with Session(harness.engine) as session, pytest.raises(ServiceError) as caught:
        embeddings.embed_document(session, document_id, EmbeddingRequest(), harness.settings)
    assert caught.value.code == expected_code
