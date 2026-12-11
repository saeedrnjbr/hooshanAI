"""Create Riton-owned storage only; never mutate application source tables.

Revision ID: 0001_riton_rag_only
Revises:
"""
from alembic import op
from sqlalchemy import inspect, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.exc import DBAPIError
from sqlmodel import SQLModel

from app import models  # register models

revision = "0001_riton_rag_only"
down_revision = None
branch_labels = None
depends_on = None

RAG_TABLES = (
    "document_chunking_state", "document_chunks", "document_chunk_embeddings",
    "excel_sheets", "excel_rows", "excel_relations",
    "conversations", "conversation_messages",
    "code_files", "code_symbols", "code_dependencies",
)


def upgrade():
    conn = op.get_bind()
    inspector = inspect(conn)
    if not inspector.has_table("document_versions"):
        raise RuntimeError("Missing external table document_versions; Riton will not create it")
    columns = {col["name"] for col in inspector.get_columns("document_versions")}
    expected = {"id", "storage_path", "rag_status", "rag_attempts", "rag_error", "rag_updated_at", "rag_next_attempt_at", "rag_lease_until"}
    if expected - columns:
        raise RuntimeError("document_versions missing required application-owned fields: " + ", ".join(sorted(expected - columns)))
    source_id_type = next(c["type"] for c in inspector.get_columns("document_versions") if c["name"] == "id")
    if not isinstance(source_id_type, PG_UUID):
        raise RuntimeError("External document_versions.id must be UUID; refusing to alter source table")
    # Existing RAG tables may have been created by historical migrations. Never
    # silently reuse their data with an incompatible foreign-key destination.
    for table in RAG_TABLES:
        if not inspector.has_table(table):
            continue
        desired = SQLModel.metadata.tables[table]
        actual_columns = {col["name"] for col in inspector.get_columns(table)}
        expected_columns = set(desired.columns.keys())
        if missing := expected_columns - actual_columns:
            raise RuntimeError(f"Existing RAG table {table} missing columns: {sorted(missing)}")
        if "document_id" in expected_columns:
            actual_id_type = next(c["type"] for c in inspector.get_columns(table) if c["name"] == "document_id")
            if not isinstance(actual_id_type, PG_UUID):
                raise RuntimeError(
                    f"Existing RAG table {table}.document_id is not UUID. "
                    "Refusing an automatic or destructive migration; migrate RAG-owned data separately."
                )
            owners = [fk for fk in inspector.get_foreign_keys(table) if fk["constrained_columns"] == ["document_id"]]
            if len(owners) != 1 or owners[0]["referred_table"] != "document_versions":
                raise RuntimeError(
                    f"Existing RAG table {table}.document_id does not reference document_versions. "
                    "No changes were made; perform an audited RAG-only FK migration."
                )
    # The application source table belongs to the host app, but pgvector is a
    # database extension required by Riton. Enable it if PostgreSQL permits it.
    # This is idempotent and does not modify document_versions or existing data.
    # PostgreSQL must have the pgvector extension package installed server-side.
    try:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    except DBAPIError as exc:
        # Keep the underlying database exception chained for private logs.
        # Transactional migration is rolled back if extension creation fails.
        raise RuntimeError(
            "Unable to enable pgvector automatically. The PostgreSQL server must "
            "have the pgvector extension installed and the database user must "
            "have permission to run CREATE EXTENSION vector. Ask the database "
            "administrator to enable it, then retry startup."
        ) from exc
    # Only RAG-owned tables are passed. The external version table is never
    # created by metadata.create_all, even when absent.
    SQLModel.metadata.create_all(conn, tables=[SQLModel.metadata.tables[name] for name in RAG_TABLES], checkfirst=True)


def downgrade():
    # Deliberately fail closed: removing RAG tables would lose indexed content.
    raise RuntimeError("Riton migrations do not automatically drop tables or data")
