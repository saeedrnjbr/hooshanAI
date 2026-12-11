"""Exercise schema bootstrap and migrations in isolated PostgreSQL schemas.

The configured database must already exist, permit CREATE SCHEMA, and have
pgvector enabled. These tests do not alter tables outside their generated
schema, and never create/drop a database or the shared vector extension.
"""

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from uuid import uuid4

import pytest
from psycopg import sql
from sqlalchemy import event, inspect, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.schema import CreateSchema, DropSchema
from sqlmodel import Session, create_engine, select

from app import bootstrap
from app.models import Document

pytestmark = pytest.mark.integration


@pytest.fixture
def empty_schema_engine() -> Iterator[Engine]:
    raw_url = os.environ.get("TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set TEST_DATABASE_URL to run real PostgreSQL integration tests.")
    url = make_url(raw_url)
    if url.get_backend_name() != "postgresql":
        pytest.fail("TEST_DATABASE_URL must point to a PostgreSQL test database.")
    url = url.set(drivername="postgresql+psycopg")
    schema = f"riton_bootstrap_{uuid4().hex}"
    admin = create_engine(url, connect_args={"connect_timeout": 5})
    engine: Engine | None = None
    schema_created = False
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
                pytest.skip("Enable pgvector in TEST_DATABASE_URL before testing bootstrap.")
            connection.execute(CreateSchema(schema))
            schema_created = True
        engine = create_engine(
            url,
            connect_args={
                "options": "-clock_timeout=10000 -cstatement_timeout=15000",
                "connect_timeout": 5,
            },
            execution_options={"schema_translate_map": {None: schema}},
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

        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        try:
            if schema_created:
                with admin.begin() as connection:
                    connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        finally:
            admin.dispose()


def create_external_tables(engine: Engine) -> None:
    # Simulate existing third-party tables; Riton must not own these DDL statements.
    with engine.begin() as connection:
        connection.execute(text("""CREATE TABLE document_versions (
            id UUID PRIMARY KEY,
            sha256 TEXT NOT NULL,
            rag_status TEXT NOT NULL DEFAULT '',
            rag_attempts INTEGER NOT NULL DEFAULT 0,
            rag_error TEXT,
            rag_updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            rag_next_attempt_at TIMESTAMPTZ,
            rag_lease_until TIMESTAMPTZ,
            owner_note TEXT NOT NULL DEFAULT 'external')"""))
        connection.execute(text("INSERT INTO document_versions (id, sha256) VALUES ('00000000-0000-4000-8000-000000000017','hoozhan.zip')"))


def test_existing_document_versions_is_untouched(empty_schema_engine):
    engine = empty_schema_engine
    create_external_tables(engine)
    with engine.connect() as conn:
        original_oids = [conn.execute(text(f"SELECT '{table}'::regclass::oid")).scalar_one()
                         for table in ('document_versions',)]
        original_columns = {
            table: [c['name'] for c in inspect(conn).get_columns(table)]
            for table in ('document_versions',)
        }
    bootstrap.initialize_database(engine)
    bootstrap.initialize_database(engine)
    with engine.connect() as conn:
        after_oids = [conn.execute(text(f"SELECT '{table}'::regclass::oid")).scalar_one()
                      for table in ('document_versions',)]
        assert original_oids == after_oids
        for table in ('document_versions',):
            assert original_columns[table] == [c['name'] for c in inspect(conn).get_columns(table)]
        assert conn.execute(text("SELECT sha256 FROM document_versions WHERE id = '00000000-0000-4000-8000-000000000017'")).scalar_one() == 'hoozhan.zip'
        assert conn.execute(text("SELECT version_num FROM riton_rag_alembic_version")).scalar_one() == '0001_riton_rag_only'
    names = set(inspect(engine).get_table_names())
    assert 'alembic_version' not in names
    assert {'document_versions', 'riton_rag_alembic_version',
            'document_chunks', 'code_files', 'excel_rows', 'conversation_messages'} <= names
    for table in ('document_chunks', 'code_files', 'excel_rows'):
        fks = [fk for fk in inspect(engine).get_foreign_keys(table)
               if fk['constrained_columns'] == ['document_id']]
        assert len(fks) == 1 and fks[0]['referred_table'] == 'document_versions'


def test_missing_document_versions_fails_without_creating_anything(empty_schema_engine):
    engine = empty_schema_engine
    with pytest.raises(RuntimeError, match='document_versions'):
        bootstrap.initialize_database(engine)
    assert inspect(engine).get_table_names() == []


def test_incomplete_external_versions_fails_without_modification(empty_schema_engine):
    engine = empty_schema_engine
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE document_versions (id UUID PRIMARY KEY, sha256 TEXT, rag_status TEXT)'))
    with pytest.raises(RuntimeError, match='missing RAG queue columns'):
        bootstrap.initialize_database(engine)
    assert set(inspect(engine).get_table_names()) == {'document_versions'}


def test_existing_wrong_fk_rolls_back_without_modifying_sources(empty_schema_engine):
    engine = empty_schema_engine
    create_external_tables(engine)
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE foreign_source (id BIGINT PRIMARY KEY)'))
        conn.execute(text('CREATE TABLE code_files (id INTEGER PRIMARY KEY, document_id BIGINT REFERENCES foreign_source(id), generation UUID NOT NULL, path TEXT NOT NULL, language VARCHAR(32) NOT NULL, line_count INTEGER NOT NULL, content TEXT NOT NULL)'))
    with pytest.raises(RuntimeError, match='document_id is not UUID'):
        bootstrap.initialize_database(engine)
    assert 'document_chunks' not in inspect(engine).get_table_names()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT sha256 FROM document_versions WHERE id='00000000-0000-4000-8000-000000000017'")).scalar_one() == 'hoozhan.zip'
