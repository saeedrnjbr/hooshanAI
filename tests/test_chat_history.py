"""Conversation behavior, especially continuity and source safety."""
from datetime import UTC, datetime
from uuid import uuid4
from unittest.mock import Mock

import pytest

from app.models import ConversationMessage
from app.services.chat_history import _is_transformation, _last_answer, _transform, _rewrite_query
from app.config import Settings


def message(content: str, role="assistant", status="answered"):
    return ConversationMessage(
        id=uuid4(), conversation_id=uuid4(), sequence=2, role=role,
        content=content, sources=[], status=status, created_at=datetime.now(UTC),
    )


@pytest.mark.parametrize("text", [
    "خب همین رو خلاصه کن", "این پاسخ را کوتاه تر کن", "نکات همینو بگو", "خلاصه کن", "summarize this",
])
def test_previous_answer_transform(text):
    assert _is_transformation(text, message("قاعده نسبی حق بیمه در این سند ..."))


def test_new_topic_needs_retrieval():
    assert not _is_transformation("علت کسر حق بیمه چیست؟", message("پاسخ قبلی"))
    assert not _is_transformation("خلاصه کن", None)
    assert not _is_transformation("خلاصه کن", message("پاسخ قبلی", status="no_context"))


def test_last_answer_ignores_user():
    old = message("previous", role="assistant")
    recent = message("new", role="user")
    assert _last_answer([old, recent]) is old


def test_rewrite_keeps_first_question():
    assert _rewrite_query("بیمه چیست؟", [], Mock()) == "بیمه چیست؟"


def test_transform_passes_previous_answer_and_evidence(monkeypatch):
    seen = []

    class FakeAI:
        def __init__(self, settings): pass
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def chat(self, messages):
            seen.extend(messages)
            return "خلاصه [S1]"

    monkeypatch.setattr("app.services.chat_history.ArvanAI", FakeAI)
    previous = message("پاسخ مستند [S1]")
    previous.sources = [{"citation_id":"S1","content":"داده", "document_id":1}]
    result = _transform("همین رو خلاصه کن", previous, Settings(_env_file=None, ai_api_key="test"))
    assert result == "خلاصه [S1]"
    assert "پاسخ مستند" in seen[-1]["content"]
