"""Embedding storage and row locks against an isolated PostgreSQL schema.

Enable pgvector in the test database before running these tests. The fixture
never creates or drops the shared extension and never touches other schemas.
"""

import os
from uuid import uuid4

import pytest
from psycopg import sql
from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema
from sqlmodel import Session, create_engine, select

from app.config import Settings
from app.errors import ServiceError
from app.models import ChunkEmbedding, ChunkingState, Document, DocumentChunk
from app.schemas_ai import EmbeddingRequest
from app.services import embeddings

pytestmark = pytest.mark.integration


@pytest.fixture
def vector_database(monkeypatch):
    raw_url = os.environ.get("TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set TEST_DATABASE_URL to run real PostgreSQL integration tests.")
    url = make_url(raw_url)
    if url.get_backend_name() != "postgresql":
        pytest.fail("TEST_DATABASE_URL must point to a PostgreSQL test database.")
    admin = create_engine(url.set(drivername="postgresql+psycopg"))
    schema = f"riton_embeddings_{uuid4().hex}"
    engine = None
    schema_created = False
    settings = Settings(
        _env_file=None,
        auto_init_db=False,
        ai_api_key="test-key-not-a-real-credential",
        ai_base_url="https://gateway.example.test/v1",
        ai_embedding_model="test-embedding-model",
        ai_embedding_batch_size=1,
    )
    provider_state = {"calls": 0, "fail_at": None}

    class Provider:
        def __init__(self, settings):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def embed(self, texts):
            provider_state["calls"] += 1
            if provider_state["calls"] == provider_state["fail_at"]:
                raise ServiceError("ai_unavailable", "Injected provider outage", 502)
            return [[1.0, 0.0, 0.0] for _ in texts]

    monkeypatch.setattr(embeddings, "ArvanAI", Provider)
    try:
        with admin.begin() as connection:
            extension_schema = connection.execute(
                text(
                    "SELECT n.nspname FROM pg_extension AS e "
                    "JOIN pg_namespace AS n ON n.oid = e.extnamespace "
                    "WHERE e.extname = 'vector'"
                )
            ).scalar_one_or_none()
            if extension_schema is None:
                pytest.skip("Enable the pgvector extension in TEST_DATABASE_URL first.")
            connection.execute(CreateSchema(schema))
            schema_created = True

        engine = create_engine(
            url.set(drivername="postgresql+psycopg"), connect_args={"connect_timeout": 5}
        )

        @event.listens_for(engine, "connect")
        def set_search_path(dbapi_connection, connection_record):
            previous_autocommit = dbapi_connection.autocommit
            dbapi_connection.autocommit = True
            try:
                dbapi_connection.execute(
                    sql.SQL("SET search_path TO {}, {}").format(
                        sql.Identifier(schema), sql.Identifier(extension_schema)
                    )
                )
            finally:
                dbapi_connection.autocommit = previous_autocommit

        # Explicit creates ensure tables belong to this isolated first schema,
        # even if extension_schema contains tables owned by another application.
        for model in (Document, ChunkingState, DocumentChunk, ChunkEmbedding):
            model.__table__.create(engine, checkfirst=False)

        generation = uuid4()
        parent_id = uuid4()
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
                    child_count=2,
                    warnings=[],
                )
            )
            for level in ("parent", "child"):
                for ordinal in range(1 if level == "parent" else 2):
                    session.add(
                        DocumentChunk(
                            id=parent_id if level == "parent" else uuid4(),
                            document_id=1,
                            generation=generation,
                            parent_id=None if level == "parent" else parent_id,
                            level=level,
                            ordinal=ordinal,
                            kind="text",
                            content=f"{level} body {ordinal}",
                            embedding_text=f"Policy\n{level} body {ordinal}",
                            token_count=5,
                            content_hash="c" * 64,
                            section_path=[],
                            source_spans=[],
                            attributes={},
                        )
                    )
                session.flush()
        yield engine, settings, provider_state
    finally:
        if engine is not None:
            engine.dispose()
        try:
            if schema_created:
                with admin.begin() as connection:
                    connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        finally:
            admin.dispose()


def test_native_vector_roundtrip_reuse_and_failed_refresh_are_atomic(vector_database):
    engine, settings, provider_state = vector_database
    with Session(engine) as session:
        response = embeddings.embed_document(session, 1, EmbeddingRequest(), settings)
    assert response.embedded_count == 2
    assert response.dimensions == 3
    assert provider_state["calls"] == 2
    with Session(engine) as session:
        distance = ChunkEmbedding.embedding.cosine_distance([1.0, 0.0, 0.0])
        rows = session.exec(select(ChunkEmbedding, distance)).all()
        assert len(rows) == 2
        assert all(float(row_distance) == pytest.approx(0.0) for _, row_distance in rows)
        previous = {
            row.chunk_id: (tuple(row.embedding), row.created_at) for row, _ in rows
        }
    with Session(engine) as session:
        response = embeddings.embed_document(session, 1, EmbeddingRequest(), settings)
    assert response.status == "unchanged"
    assert provider_state["calls"] == 2

    provider_state["fail_at"] = 4
    with Session(engine) as session, pytest.raises(ServiceError) as caught:
        embeddings.embed_document(session, 1, EmbeddingRequest(force=True), settings)
    assert caught.value.code == "ai_unavailable"
    with Session(engine) as session:
        after = {
            row.chunk_id: (tuple(row.embedding), row.created_at)
            for row in session.exec(select(ChunkEmbedding)).all()
        }
    assert after == previous


def test_existing_document_lock_excludes_embedding_without_provider_charge(vector_database):
    engine, settings, provider_state = vector_database
    with Session(engine) as owner, owner.begin():
        owner.exec(select(Document).where(Document.id == 1).with_for_update()).one()
        with Session(engine) as contender, pytest.raises(ServiceError) as caught:
            embeddings.embed_document(contender, 1, EmbeddingRequest(), settings)
        assert caught.value.code == "document_busy"
        assert caught.value.status_code == 409
        assert provider_state["calls"] == 0
    with Session(engine) as session:
        assert embeddings.embed_document(session, 1, EmbeddingRequest(), settings).embedded_count == 2
