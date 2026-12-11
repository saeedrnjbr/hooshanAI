"""Regression guard for document-free conversations (stdlib-only static checks)."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def text(relative):
    return (ROOT / relative).read_text()


def test_conversation_create_allows_empty_document_ids():
    source = text('app/schemas_chat.py')
    assert 'document_ids: list[UUID] = Field(default_factory=list, max_length=100)' in source
    assert '"chat"' in source


def test_regular_messages_bypass_rag_when_no_documents():
    source = text('app/services/chat_history.py')
    assert 'plain_chat = not conversation.document_ids' in source
    assert 'answer = ai.chat(_plain_chat_messages(payload.question, history))' in source
    assert 'mode = "chat" if plain_chat' in source


def test_stream_messages_bypass_rag_when_no_documents():
    source = text('app/services/streaming.py')
    assert 'plain_chat = not conversation.document_ids' in source
    assert 'messages = _plain_chat_messages(payload.question, history)' in source
    assert 'if not sources and not follow_up and not plain_chat:' in source


def test_all_modified_modules_parse():
    for relative in ('app/schemas_chat.py', 'app/services/chat_history.py', 'app/services/streaming.py'):
        ast.parse(text(relative))
