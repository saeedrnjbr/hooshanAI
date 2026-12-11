"""Regression contract: conversation filters must use indexed version IDs."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def src(relative):
    return (ROOT / relative).read_text()

def test_chunks_are_keyed_by_document_versions_id():
    models = src("app/models.py")
    assert 'foreign_key="document_versions.id"' in models
    assert 'class DocumentChunk' in models
    assert 'document_id: UUID' in models

def test_new_conversations_validate_version_ids():
    history = src("app/services/chat_history.py")
    assert 'select(DocumentVersion.id).where(DocumentVersion.id.in_(unique_ids))' in history
    assert 'document_ids=_version_ids(session, payload.document_ids)' in history
    assert 'invalid_document_version_ids' in history
    assert 'return []  # A normal chat without RAG is valid.' in history

def test_existing_conversations_can_change_version_ids():
    main = src("app/main.py")
    history = src("app/services/chat_history.py")
    assert '@router.patch("/conversations/{conversation_id}"' in main
    assert 'conversation.document_ids = _version_ids(session, payload.document_ids)' in history
    assert 'with conversation_guard(conversation_id):' in history

def test_regular_and_streaming_messages_reject_invalid_stored_ids():
    history = src("app/services/chat_history.py")
    streaming = src("app/services/streaming.py")
    assert '_version_ids(session, conversation.document_ids)' in history
    assert '_version_ids(session, conversation.document_ids)' in streaming

def test_no_migration_touches_application_table():
    assert 'ALTER TABLE' not in src("app/services/chat_history.py")
    assert 'document_versions.document_id' not in src("app/services/chat_history.py")
