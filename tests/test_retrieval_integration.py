"""Check real pgvector distance/order/filter behavior in a private test schema."""

import hashlib
import os
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.schema import CreateSchema, DropSchema
from sqlmodel import Session, create_engine, text

from app.config import Settings
from app.models import ChunkEmbedding, ChunkingState, Document, DocumentChunk
from app.schemas_ai import SearchRequest
from app.services import retrieval
from app.services.ai import embedding_namespace

pytestmark = pytest.mark.integration


@pytest.fixture
def vector_engine() -> Iterator[Engine]:
    raw_url = os.environ.get("TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set TEST_DATABASE_URL to run real PostgreSQL integration tests.")
    url = make_url(raw_url)
    if url.get_backend_name() != "postgresql":
        pytest.fail("TEST_DATABASE_URL must point to a PostgreSQL test database.")
    url = url.set(drivername="postgresql+psycopg")
    schema = f"riton_retrieval_{uuid4().hex}"
    admin = create_engine(url, connect_args={"connect_timeout": 5})
    engine: Engine | None = None
    created = False
    try:
        with admin.begin() as connection:
            installed = connection.execute(
                text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")
            ).scalar_one()
            if not installed:
                pytest.fail("Enable pgvector in the test database before retrieval integration tests.")
            connection.execute(CreateSchema(schema))
            created = True
        engine = create_engine(
            url,
            connect_args={
                "options": f"-csearch_path={schema},public -cstatement_timeout=15000",
                "connect_timeout": 5,
            },
        )
        # Always CREATE in our schema. A checkfirst lookup could otherwise find
        # identically named application tables through the public search path.
        for model in (Document, ChunkingState, DocumentChunk, ChunkEmbedding):
            model.__table__.create(engine, checkfirst=False)
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        try:
            if created:
                with admin.begin() as connection:
                    connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        finally:
            admin.dispose()


def seed_vectors(engine: Engine, settings: Settings):
    namespace = embedding_namespace(settings)
    generations = {1: uuid4(), 2: uuid4()}
    parents = {}
    children = {}
    with Session(engine) as session, session.begin():
        for document_id in (1, 2):
            session.add(
                Document(id=document_id, storage_path="a" * 64)
            )
        session.flush()
        for document_id in (1, 2):
            session.add(
                ChunkingState(
                    document_id=document_id,
                    generation=generations[document_id],
                    source_sha256="a" * 64,
                    pipeline_fingerprint="b" * 64,
                    document_title=f"Document {document_id}",
                    tokenizer="test",
                    options={},
                    parent_count=1,
                    child_count=6 if document_id == 1 else 1,
                    warnings=[],
                )
            )
            parent = DocumentChunk(
                id=uuid4(), document_id=document_id, generation=generations[document_id],
                parent_id=None, level="parent", ordinal=0, kind="text",
                content=f"Parent context {document_id}", embedding_text=f"Parent context {document_id}",
                token_count=4, content_hash="c" * 64, section_path=["Section"],
                source_spans=[{"block_index": document_id}], attributes={},
            )
            parents[document_id] = parent
            session.add(parent)
        session.flush()
        cases = [
            ("best", 1, [1.0, 0.0, 0.0], namespace, settings.ai_embedding_model, generations[1]),
            ("second", 1, [0.6, 0.8, 0.0], namespace, settings.ai_embedding_model, generations[1]),
            ("wrong_namespace", 1, [1.0, 0.0, 0.0], "f" * 64, settings.ai_embedding_model, generations[1]),
            ("stale", 1, [1.0, 0.0, 0.0], namespace, settings.ai_embedding_model, uuid4()),
            ("different_dimension", 1, [1.0, 0.0], namespace, settings.ai_embedding_model, generations[1]),
            ("wrong_model", 1, [1.0, 0.0, 0.0], namespace, "other-model", generations[1]),
            ("other_document", 2, [0.8, 0.6, 0.0], namespace, settings.ai_embedding_model, generations[2]),
        ]
        for ordinal, (label, document_id, vector, row_namespace, model, generation) in enumerate(cases):
            child = DocumentChunk(
                id=uuid4(), document_id=document_id, generation=generation,
                parent_id=parents[document_id].id, level="child", ordinal=ordinal, kind="text",
                content=label, embedding_text=label, token_count=2, content_hash="d" * 64,
                section_path=["Section"], source_spans=[{"block_index": ordinal}], attributes={},
            )
            children[label] = child.id
            session.add(child)
            session.flush()
            session.add(
                ChunkEmbedding(
                    chunk_id=child.id, namespace=row_namespace, document_id=document_id,
                    generation=generation, model=model, dimensions=len(vector),
                    embedding_text_hash=hashlib.sha256(label.encode()).hexdigest(), embedding=vector,
                )
            )
    return children


def test_real_pgvector_ranking_excludes_stale_models_and_dimensions(vector_engine, monkeypatch):
    settings = Settings(_env_file=None, ai_api_key="integration-test-key")
    children = seed_vectors(vector_engine, settings)
    calls = []

    class FakeAI:
        def __init__(self, _settings):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def embed(self, texts):
            calls.append(texts)
            return [[1.0, 0.0, 0.0]]

    monkeypatch.setattr(retrieval, "ArvanAI", FakeAI)
    with Session(vector_engine) as session:
        response = retrieval.semantic_search(session, SearchRequest(query="test", top_k=10), settings)
        assert [item.chunk_id for item in response.items] == [
            children["best"], children["other_document"], children["second"]
        ]
        assert [item.score for item in response.items] == pytest.approx([1.0, 0.8, 0.6])
        assert [item.parent_content for item in response.items] == [
            "Parent context 1", "Parent context 2", "Parent context 1"
        ]
    with Session(vector_engine) as session:
        filtered = retrieval.semantic_search(
            session, SearchRequest(query="test", document_ids=[1], min_score=0.7), settings
        )
        assert [item.chunk_id for item in filtered.items] == [children["best"]]
    with Session(vector_engine) as session:
        empty = retrieval.semantic_search(
            session, SearchRequest(query="test", document_ids=[999]), settings
        )
        assert empty.items == []
    assert len(calls) == 2
