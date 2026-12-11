"""Exercise SQLModel persistence and compatibility with the deployed schema."""

import importlib.util
import re
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlmodel import Session, create_engine, select

from app.models import ChunkEmbedding, ChunkingState, Document, DocumentChunk
from app.services.chunk_documents import chunk_response, state_response


def test_document_version_roundtrip_uses_sqlmodel_and_storage_path():
    engine = create_engine("sqlite://")
    Document.__table__.create(engine)
    try:
        with Session(engine) as session:
            document_id = uuid4()
            session.add(Document(id=document_id, storage_path="a" * 64))
            session.commit()
        with Session(engine) as session:
            stored = session.get(Document, document_id)
            assert stored.storage_path == "a" * 64
            assert stored.rag_status == ""
            stored.storage_path = "b" * 64
            session.add(stored)
            session.commit()
        with Session(engine) as session:
            assert session.get(Document, document_id).storage_path == "b" * 64
    finally:
        engine.dispose()


def test_sqlmodel_postgresql_schema_matches_existing_migration(monkeypatch):
    """The ORM switch must not silently require new columns or lose constraints."""
    migration_path = Path(__file__).parents[1] / "alembic/versions/0001_chunk_storage.py"
    spec = importlib.util.spec_from_file_location(
        "chunk_storage_migration_contract", migration_path
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    output = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output}
    )
    monkeypatch.setattr(migration, "context", SimpleNamespace(is_offline_mode=lambda: True))
    monkeypatch.setattr(migration, "op", Operations(context))
    migration.upgrade()

    def normalized(sql: str) -> str:
        return re.sub(r"\s+", " ", sql).strip().rstrip(";")

    migration_sql = normalized(output.getvalue())
    for model in (ChunkingState, DocumentChunk):
        expected = normalized(
            str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))
        )
        assert "REFERENCES document_versions" in expected
        assert "REFERENCES documents" in migration_sql
        for index in model.__table__.indexes:
            assert (
                normalized(str(CreateIndex(index).compile(dialect=postgresql.dialect())))
                in migration_sql
            )



def test_pgvector_model_matches_embedding_migration_and_downgrade_keeps_extension(monkeypatch):
    migration_path = Path(__file__).parents[1] / "alembic/versions/0002_chunk_embeddings.py"
    spec = importlib.util.spec_from_file_location("embedding_migration_contract", migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    output = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output}
    )
    monkeypatch.setattr(migration, "context", SimpleNamespace(is_offline_mode=lambda: True))
    monkeypatch.setattr(migration, "op", Operations(context))
    migration.upgrade()

    def normalized(sql: str) -> str:
        return re.sub(r"\s+", " ", sql).strip().rstrip(";")

    generated = normalized(output.getvalue())
    assert "CREATE EXTENSION IF NOT EXISTS vector" in generated
    expected = normalized(
        str(CreateTable(ChunkEmbedding.__table__).compile(dialect=postgresql.dialect()))
    )
    assert "REFERENCES document_versions" in expected
    assert "REFERENCES documents" in generated
    for index in ChunkEmbedding.__table__.indexes:
        assert normalized(str(CreateIndex(index).compile(dialect=postgresql.dialect()))) in generated
    assert migration.down_revision == "0001_chunk_storage"

    output.seek(0)
    output.truncate()
    migration.downgrade()
    downgraded = output.getvalue()
    assert "DROP TABLE document_chunk_embeddings" in downgraded
    assert "DROP EXTENSION" not in downgraded


def test_reserved_metadata_column_survives_sqlmodel_and_response_conversion():
    generation = uuid4()
    source_metadata = {"document_title": "راهنما", "section_id": 2, "context_truncated": False}
    chunk = DocumentChunk.model_validate(
        {
            "id": uuid4(),
            "document_id": 17,
            "generation": generation,
            "level": "parent",
            "ordinal": 0,
            "kind": "text",
            "content": "متن منبع",
            "embedding_text": "Document: راهنما\n\nمتن منبع",
            "token_count": 14,
            "content_hash": "a" * 64,
            "section_path": ["آغاز"],
            "source_spans": [{"block_index": 1}],
            "attributes": source_metadata,
        }
    )
    response = chunk_response(chunk)
    assert response.metadata == source_metadata
    assert response.parent_id is None
    assert response.content == "متن منبع"
    assert response.model_dump(mode="json")["generation"] == str(generation)
    assert chunk.created_at.utcoffset().total_seconds() == 0


def test_fully_initialized_state_can_be_updated_with_sqlmodel():
    state = ChunkingState.model_validate(
        {
            "document_id": 17,
            "generation": uuid4(),
            "source_sha256": "a" * 64,
            "pipeline_fingerprint": "b" * 64,
            "document_title": "راهنما",
            "tokenizer": "test",
            "options": {"child_tokens": 400},
            "parent_count": 1,
            "child_count": 2,
            "warnings": [],
        }
    )
    updated = state.sqlmodel_update({"child_count": 3, "warnings": ["sample warning"]})
    assert updated is state
    response = state_response(state)
    assert response.document_id == 17
    assert response.child_count == 3
    assert response.warnings == ["sample warning"]
    assert response.updated_at.utcoffset().total_seconds() == 0
