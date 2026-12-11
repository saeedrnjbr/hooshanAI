"""Exercise the chunking API against an isolated schema in real PostgreSQL.

Run with TEST_DATABASE_URL pointing at a disposable/test PostgreSQL database.
Only a randomly named schema created by each test is modified or dropped.
The HTTP download boundary serves a mutable local fixture; downloader transport
behavior is verified separately in test_source.py.
"""

import os
import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
from docx import Document as WordDocument
from docx.oxml import OxmlElement
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import StatementError
from sqlalchemy.schema import CreateSchema, DropSchema
from sqlalchemy.sql.dml import Delete
from sqlmodel import Session, create_engine, delete, func, select

from app.chunking.tokenizer import get_tokenizer
from app.config import Settings, get_settings
from app.database import get_read_session, get_session
from app.main import app
from app.models import ChunkingState, Document, DocumentChunk
from app.services.source import _validate_docx

pytestmark = pytest.mark.integration


@dataclass
class Harness:
    engine: Engine
    client: TestClient
    settings: Settings
    source: Path
    headers: dict[str, str]


def _write_source(path: Path) -> None:
    document = WordDocument()
    document.core_properties.title = "راهنمای آزمون"
    document.add_heading("مرخصی", 1)
    for number in range(12):
        document.add_paragraph(
            f"بند {number}: کارمند باید درخواست مرخصی را در سامانه ثبت کند. "
            "مدیر مستقیم برنامهٔ تیم را بررسی می‌کند و نتیجه را در همان درخواست می‌نویسد. "
            "در صورت نیاز به اصلاح، مدارک تازه به درخواست قبلی اضافه می‌شود."
        )
    document.add_heading("مدارک", 2)
    document.add_paragraph("گواهی مربوط باید خوانا باشد و تاریخ درخواست را پوشش دهد.")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "نوع درخواست"
    table.rows[0].cells[1].text = "مدرک"
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    row = table.add_row()
    row.cells[0].text = "استعلاجی"
    row.cells[1].text = "گواهی مربوط"
    document.save(path)


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    raw_url = os.environ.get("TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set TEST_DATABASE_URL to run real PostgreSQL integration tests.")
    url = make_url(raw_url)
    if url.get_backend_name() != "postgresql":
        pytest.fail("TEST_DATABASE_URL must point to a PostgreSQL test database.")
    url = url.set(drivername="postgresql+psycopg")
    schema = f"riton_test_{uuid4().hex}"
    admin = create_engine(url, pool_pre_ping=True)
    engine: Engine | None = None
    old_overrides = app.dependency_overrides.copy()
    try:
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))
        engine = create_engine(
            url,
            pool_pre_ping=True,
            connect_args={"options": f"-csearch_path={schema}", "connect_timeout": 5},
        )
        # These original chunking tests do not require the server-side
        # pgvector installation. Create only their three tables explicitly.
        Document.__table__.create(engine, checkfirst=False)
        ChunkingState.__table__.create(engine, checkfirst=False)
        DocumentChunk.__table__.create(engine, checkfirst=False)
        root = tmp_path / "documents"
        root.mkdir()
        source = root / "example.docx"
        _write_source(source)
        settings = Settings(
            _env_file=None,
            auto_init_db=False,  # This fixture already creates its isolated schema.
            database_url=url.render_as_string(hide_password=False),
            api_key="integration-secret",
            tokenizer_backend="tiktoken",
            tokenizer_name="cl100k_base",
            child_tokens=400,
            parent_tokens=1600,
            overlap_tokens=40,
            file_base_url="https://files.example.test/uploads/",
        )
        source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
        source_url = f"https://files.example.test/uploads/{source_sha}"
        with Session(engine) as session, session.begin():
            session.add(Document(id=1, storage_path=source_sha))

        def fixture_download(file_url: str, download_settings: Settings) -> bytes:
            assert file_url == source_url
            data = source.read_bytes()
            _validate_docx(data, download_settings)
            return data

        monkeypatch.setattr("app.services.chunk_documents.read_document", fixture_download)

        def sessions():
            with Session(engine, expire_on_commit=False) as session:
                yield session

        def read_sessions():
            with Session(
                engine.execution_options(isolation_level="REPEATABLE READ"),
                expire_on_commit=False,
            ) as session:
                yield session

        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_session] = sessions
        app.dependency_overrides[get_read_session] = read_sessions
        # lifespan calls the function directly rather than through Depends.
        monkeypatch.setattr("app.main.get_settings", lambda: settings)
        with TestClient(app) as client:
            yield Harness(engine, client, settings, source, {"X-API-Key": "integration-secret"})
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(old_overrides)
        if engine is not None:
            engine.dispose()
        try:
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        finally:
            admin.dispose()


def _chunk(harness: Harness, payload: dict | None = None) -> dict:
    arguments = {} if payload is None else {"json": payload}
    response = harness.client.post("/documents/1/chunk", headers=harness.headers, **arguments)
    assert response.status_code == 200, response.text
    return response.json()


def _snapshot(engine: Engine) -> tuple:
    """Capture committed state and all persisted chunk evidence independently of the API."""
    with Session(engine) as session:
        state = session.get(ChunkingState, 1)
        assert state is not None
        state_values = (
            state.generation,
            state.source_sha256,
            state.pipeline_fingerprint,
            state.parent_count,
            state.child_count,
            state.updated_at,
            state.warnings,
        )
        chunks = session.exec(
            select(
                DocumentChunk.id,
                DocumentChunk.generation,
                DocumentChunk.parent_id,
                DocumentChunk.level,
                DocumentChunk.ordinal,
                DocumentChunk.content,
                DocumentChunk.embedding_text,
                DocumentChunk.token_count,
                DocumentChunk.content_hash,
            ).order_by(DocumentChunk.id)
        ).all()
        return state_values, [tuple(row) for row in chunks]


def test_post_without_body_persists_parent_child_chunks_with_real_token_budgets(harness):
    response = _chunk(harness)
    assert response["status"] == "completed"
    assert response["document_id"] == 1
    assert response["parent_count"] > 0
    assert response["child_count"] > 1
    tokenizer = get_tokenizer()
    with Session(harness.engine) as session:
        rows = session.exec(select(DocumentChunk)).all()
        parents = {row.id: row for row in rows if row.level == "parent"}
        children = [row for row in rows if row.level == "child"]
        assert len(parents) == response["parent_count"]
        assert len(children) == response["child_count"]
        assert len(rows) == len(parents) + len(children)
        for row in rows:
            limit = 1600 if row.level == "parent" else 400
            assert 0 < row.token_count == tokenizer.count(row.embedding_text) <= limit
            assert row.source_spans
            assert str(row.generation) == response["generation"]
        assert all(child.parent_id in parents for child in children)
        assert all(
            child.section_path == parents[child.parent_id].section_path for child in children
        )


def test_unchanged_result_preserves_ids_generation_and_update_time(harness):
    first = _chunk(harness)
    before = _snapshot(harness.engine)
    second = _chunk(harness)
    assert second["status"] == "unchanged"
    assert second["generation"] == first["generation"]
    assert second["updated_at"] == first["updated_at"]
    assert _snapshot(harness.engine) == before


def test_force_reprocesses_without_duplicate_chunks(harness):
    first = _chunk(harness)
    before = _snapshot(harness.engine)
    second = _chunk(harness, {"force": True})
    after = _snapshot(harness.engine)
    assert second["status"] == "completed"
    assert second["parent_count"] == first["parent_count"]
    assert second["child_count"] == first["child_count"]
    assert after[1] == before[1]
    assert len(after[1]) == second["parent_count"] + second["child_count"]


def test_changed_file_replaces_the_generation_and_old_chunk_ids(harness):
    first = _chunk(harness)
    old_ids = {row[0] for row in _snapshot(harness.engine)[1]}
    document = WordDocument(harness.source)
    document.add_heading("اصلاحیه", 1)
    document.add_paragraph("این اصلاحیه فقط در نسخهٔ تازهٔ سند وجود دارد.")
    document.save(harness.source)
    second = _chunk(harness)
    assert second["status"] == "completed"
    assert second["generation"] != first["generation"]
    assert second["source_sha256"] != first["source_sha256"]
    assert second["pipeline_fingerprint"] == first["pipeline_fingerprint"]
    snapshot = _snapshot(harness.engine)
    assert {str(row[1]) for row in snapshot[1]} == {second["generation"]}
    assert not old_ids.intersection(row[0] for row in snapshot[1])
    assert any("اصلاحیه" in row[5] for row in snapshot[1])
    stale = harness.client.get(f"/chunks/{next(iter(old_ids))}", headers=harness.headers)
    assert stale.status_code == 404


def test_changed_options_invalidate_result_without_changing_source_hash(harness):
    first = _chunk(harness)
    second = _chunk(harness, {"child_tokens": 256, "overlap_tokens": 20})
    assert second["status"] == "completed"
    assert second["source_sha256"] == first["source_sha256"]
    assert second["pipeline_fingerprint"] != first["pipeline_fingerprint"]
    assert second["generation"] != first["generation"]
    with Session(harness.engine) as session:
        children = session.exec(select(DocumentChunk).where(DocumentChunk.level == "child")).all()
        assert children and all(0 < row.token_count <= 256 for row in children)


def test_invalid_source_preserves_previous_successful_generation(harness):
    _chunk(harness)
    before = _snapshot(harness.engine)
    harness.source.write_bytes(b"not a DOCX archive")
    result = harness.client.post("/documents/1/chunk", headers=harness.headers)
    assert result.status_code == 422
    assert result.json()["error"]["code"] == "invalid_docx"
    assert _snapshot(harness.engine) == before


def test_database_failure_after_delete_rolls_back_old_chunks_and_state(harness):
    _chunk(harness)
    before = _snapshot(harness.engine)
    failures: list[bool] = []

    class FailAfterDeleteSession(Session):
        fail_next_flush = False

        def exec(self, statement, *args, **kwargs):
            result = super().exec(statement, *args, **kwargs)
            if isinstance(statement, Delete) and statement.table.name == "document_chunks":
                self.fail_next_flush = True
            return result

        def flush(self, objects=None):
            if self.fail_next_flush:
                self.fail_next_flush = False
                failures.append(True)
                raise StatementError(
                    "Injected failure after DELETE", None, None, RuntimeError("test")
                )
            return super().flush(objects)

    def failing_sessions():
        with FailAfterDeleteSession(harness.engine, expire_on_commit=False) as session:
            yield session

    app.dependency_overrides[get_session] = failing_sessions
    response = harness.client.post(
        "/documents/1/chunk", headers=harness.headers, json={"force": True}
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"
    assert failures == [True]
    assert _snapshot(harness.engine) == before


def test_existing_postgresql_row_lock_returns_conflict_without_partial_writes(harness):
    with Session(harness.engine) as locking_session, locking_session.begin():
        locking_session.exec(select(Document).where(Document.id == 1).with_for_update()).one()
        response = harness.client.post("/documents/1/chunk", headers=harness.headers)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "document_busy"
        assert response.headers["Retry-After"] == "5"
    with Session(harness.engine) as session:
        assert session.get(ChunkingState, 1) is None
        assert session.exec(select(func.count()).select_from(DocumentChunk)).one() == 0
    assert _chunk(harness)["status"] == "completed"


def test_not_found_not_processed_and_authentication(harness):
    unauthorized = harness.client.post("/documents/1/chunk")
    assert unauthorized.status_code == 401
    invalid_key = harness.client.get("/documents/1/chunking", headers={"X-API-Key": "wrong"})
    assert invalid_key.status_code == 401
    missing = harness.client.post("/documents/999/chunk", headers=harness.headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "document_not_found"
    pending = harness.client.get("/documents/1/chunking", headers=harness.headers)
    assert pending.status_code == 404
    assert pending.json()["error"]["code"] == "document_not_processed"
    missing_chunk = harness.client.get(f"/chunks/{uuid4()}", headers=harness.headers)
    assert missing_chunk.status_code == 404
    assert harness.client.get("/health/live").status_code == 200
    # This fixture intentionally omits the embedding table. Full v0.3 readiness
    # must report that incomplete schema while the original chunk routes work.
    readiness = harness.client.get("/health/ready")
    assert readiness.status_code == 503
    assert readiness.json()["error"]["code"] == "schema_not_ready"


def test_pagination_state_and_retrieving_a_childs_parent(harness):
    completed = _chunk(harness)
    first_response = harness.client.get(
        "/documents/1/chunks?level=child&limit=1&offset=0", headers=harness.headers
    )
    second_response = harness.client.get(
        "/documents/1/chunks?level=child&limit=1&offset=1", headers=harness.headers
    )
    assert first_response.status_code == second_response.status_code == 200
    first, second = first_response.json(), second_response.json()
    assert first["total"] == second["total"] == completed["child_count"]
    assert first["generation"] == second["generation"] == completed["generation"]
    assert first["limit"] == 1 and first["offset"] == 0
    assert second["offset"] == 1
    assert len(first["items"]) == len(second["items"]) == 1
    assert first["items"][0]["id"] != second["items"][0]["id"]
    child = first["items"][0]
    parent_response = harness.client.get(f"/chunks/{child['parent_id']}", headers=harness.headers)
    assert parent_response.status_code == 200
    parent = parent_response.json()
    assert parent["id"] == child["parent_id"]
    assert parent["level"] == "parent" and parent["parent_id"] is None
    assert parent["document_id"] == child["document_id"] == 1
    assert parent["generation"] == child["generation"]
    assert parent["section_path"] == child["section_path"]
    status = harness.client.get("/documents/1/chunking", headers=harness.headers)
    assert status.status_code == 200
    assert status.json()["generation"] == completed["generation"]
    empty_page = harness.client.get(
        f"/documents/1/chunks?offset={completed['child_count']}", headers=harness.headers
    )
    assert empty_page.status_code == 200
    assert empty_page.json()["items"] == []


def test_deleting_document_cascades_state_and_all_chunks(harness):
    _chunk(harness)
    with Session(harness.engine) as session, session.begin():
        session.exec(delete(Document).where(Document.id == 1))
    with Session(harness.engine) as session:
        assert session.get(ChunkingState, 1) is None
        assert session.exec(select(func.count()).select_from(DocumentChunk)).one() == 0
    response = harness.client.get("/documents/1/chunks", headers=harness.headers)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "document_not_found"
