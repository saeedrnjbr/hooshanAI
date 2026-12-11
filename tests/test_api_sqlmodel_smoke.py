"""Run the actual API, parser, chunker and SQLModel transaction in-process.

SQLite is used only for this regression smoke test, with a temporary JSONB DDL
compiler shim. This verifies application wiring and persistence, not PostgreSQL
row locks, JSONB operators, isolation levels or driver behavior. Only the HTTP
download boundary is mocked; PostgreSQL-specific tests remain separate.
"""

import hashlib
from collections.abc import Iterator
from io import BytesIO

import pytest
from docx import Document as WordDocument
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles, deregister
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import Settings, get_settings
from app.database import get_read_session, get_session
from app.main import app
from app.models import ChunkingState, Document, DocumentChunk
from app.services.source import _validate_docx


@pytest.fixture
def api_with_sqlmodel(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple]:
    @compiles(JSONB, "sqlite")
    def compile_jsonb_for_sqlite(type_, compiler, **kwargs):
        return "JSON"

    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, connection_record):
        connection.execute("PRAGMA foreign_keys = ON")

    old_overrides = app.dependency_overrides.copy()
    source_url = None
    # This fixture supplies its own SQLite schema; PostgreSQL bootstrap is tested separately.
    settings = Settings(_env_file=None, api_key="smoke-key", auto_init_db=False)
    word = WordDocument()
    word.add_heading("راهنمای درخواست", 1)
    for number in range(6):
        word.add_paragraph(
            f"بند {number}: درخواست باید در سامانه ثبت شود. "
            "مدیر نتیجه را در همان درخواست ثبت می‌کند. "
            "در صورت نیاز به اطلاعات بیشتر، مدارک به درخواست قبلی اضافه می‌شود."
        )
    output = BytesIO()
    word.save(output)
    downloaded = {"content": output.getvalue(), "calls": 0}
    digest = hashlib.sha256(downloaded["content"]).hexdigest()
    source_url = f"https://files.example.test/uploads/{digest}"
    settings.file_base_url = "https://files.example.test/uploads/"

    def fixture_download(url: str, download_settings: Settings) -> bytes:
        assert url == source_url
        downloaded["calls"] += 1
        content = downloaded["content"]
        _validate_docx(content, download_settings)
        return content

    def sessions():
        with Session(engine, expire_on_commit=False) as session:
            yield session

    try:
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session, session.begin():
            session.add(Document(id=1, storage_path=digest))
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_session] = sessions
        app.dependency_overrides[get_read_session] = sessions
        monkeypatch.setattr("app.main.get_settings", lambda: settings)
        monkeypatch.setattr("app.services.chunk_documents.read_document", fixture_download)
        with TestClient(app) as client:
            yield client, engine, downloaded
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(old_overrides)
        engine.dispose()
        deregister(JSONB)


def test_full_api_sqlmodel_lifecycle_preserves_chunks_on_failure(api_with_sqlmodel):
    client, engine, downloaded = api_with_sqlmodel
    headers = {"X-API-Key": "smoke-key"}

    # No request body: defaults traverse the complete service and commit real rows.
    first = client.post("/documents/1/chunk", headers=headers)
    assert first.status_code == 200, first.text
    completed = first.json()
    assert completed["status"] == "completed"
    assert completed["parent_count"] > 0 and completed["child_count"] > 1

    page_response = client.get("/documents/1/chunks?level=child", headers=headers)
    assert page_response.status_code == 200, page_response.text
    page = page_response.json()
    assert page["total"] == completed["child_count"]
    child = page["items"][0]
    assert child["source_spans"] and child["metadata"]["document_title"]
    assert 0 < child["token_count"] <= 400
    parent = client.get(f"/chunks/{child['parent_id']}", headers=headers)
    assert parent.status_code == 200, parent.text
    assert parent.json()["level"] == "parent"
    assert child["content"] in parent.json()["content"]

    def snapshot():
        with Session(engine) as session:
            state = session.get(ChunkingState, 1)
            rows = session.exec(select(DocumentChunk).order_by(DocumentChunk.id)).all()
            return state.generation, [
                (row.id, row.parent_id, row.content, row.attributes) for row in rows
            ]

    original = snapshot()
    assert len(original[1]) == completed["parent_count"] + completed["child_count"]
    repeated = client.post("/documents/1/chunk", headers=headers)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["status"] == "unchanged"
    assert repeated.json()["generation"] == completed["generation"]
    assert snapshot() == original

    forced = client.post("/documents/1/chunk", headers=headers, json={"force": True})
    assert forced.status_code == 200, forced.text
    assert forced.json()["status"] == "completed"
    assert forced.json()["child_count"] == completed["child_count"]
    assert snapshot() == original

    downloaded["content"] = b"not a DOCX archive"
    failed = client.post("/documents/1/chunk", headers=headers)
    assert failed.status_code == 422, failed.text
    assert failed.json()["error"]["code"] == "invalid_docx"
    assert snapshot() == original
    assert downloaded["calls"] == 4
