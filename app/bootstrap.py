"""Safe RAG schema bootstrap for an application-owned PostgreSQL database.

NEVER creates, drops, or alters the external document_versions table. Only migrations
may create RAG-owned tables and their separate migration ledger.
"""
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Connection, Engine
from sqlmodel import String, func, inspect, select
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from app.database import get_engine

DATABASE_INIT_LOCK_ID = int.from_bytes(b"RITON_DB", "big")
REQUIRED_VERSION_COLUMNS = {
    "id", "storage_path", "rag_status", "rag_attempts", "rag_error",
    "rag_updated_at", "rag_next_attempt_at", "rag_lease_until",
}


def _validate_document_versions(connection: Connection) -> None:
    inspector = inspect(connection)
    if not inspector.has_table("document_versions"):
        raise RuntimeError(
            "Existing application table 'document_versions' not found. "
            "Riton will not create or change application-owned tables."
        )
    columns = {col["name"]: col for col in inspector.get_columns("document_versions")}
    missing = REQUIRED_VERSION_COLUMNS - set(columns)
    if missing:
        raise RuntimeError(
            "Application-owned document_versions is missing RAG queue columns: "
            + ", ".join(sorted(missing))
            + ". Apply schema changes in the owning application; Riton will not ALTER it."
        )
    if not isinstance(columns["id"]["type"], PG_UUID):
        raise RuntimeError("document_versions.id must be UUID; Riton will not alter the external table")
    if inspector.get_pk_constraint("document_versions")["constrained_columns"] != ["id"]:
        raise RuntimeError("document_versions.id must be the sole primary key")
    if not isinstance(columns["rag_status"]["type"], String):
        raise RuntimeError("document_versions.rag_status must be a string column")
    if not isinstance(columns["storage_path"]["type"], String):
        raise RuntimeError("document_versions.storage_path must be a string filename")


def _validate_rag_uuid_links(connection: Connection) -> None:
    """Protect previously migrated databases too (Alembic head may skip upgrade)."""
    from sqlalchemy.dialects.postgresql import UUID as PG_UUID

    inspector = inspect(connection)
    rag_tables = (
        "document_chunking_state", "document_chunks", "document_chunk_embeddings",
        "excel_sheets", "excel_rows", "excel_relations", "code_files",
        "code_symbols", "code_dependencies",
    )
    for table in rag_tables:
        if not inspector.has_table(table):
            continue
        columns = {col["name"]: col["type"] for col in inspector.get_columns(table)}
        if "document_id" not in columns or not isinstance(columns["document_id"], PG_UUID):
            raise RuntimeError(
                f"Existing RAG table {table}.document_id must be UUID. "
                "Riton refuses to modify or delete existing data. "
                "Migrate RAG-only tables separately after backup."
            )
        refs = [fk for fk in inspector.get_foreign_keys(table)
                if fk["constrained_columns"] == ["document_id"]]
        if len(refs) != 1 or refs[0]["referred_table"] != "document_versions":
            raise RuntimeError(
                f"Existing RAG table {table}.document_id must reference document_versions.id."
            )


def initialize_database(engine: Engine | None = None) -> None:
    selected_engine = engine if engine is not None else get_engine()
    if selected_engine.dialect.name != "postgresql":
        raise RuntimeError("Riton schema initialization requires PostgreSQL")
    root = Path(__file__).resolve().parent.parent
    config_path, migrations_path = root / "alembic.ini", root / "alembic"
    if not config_path.is_file() or not (migrations_path / "env.py").is_file():
        raise RuntimeError("Alembic resources missing")
    with selected_engine.begin() as connection:
        connection.execute(select(func.pg_advisory_xact_lock(DATABASE_INIT_LOCK_ID)))
        _validate_document_versions(connection)
        config = Config(str(config_path), attributes={"connection": connection})
        config.set_main_option("script_location", str(migrations_path).replace("%", "%%"))
        command.upgrade(config, "head")
        _validate_rag_uuid_links(connection)
