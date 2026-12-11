"""Async learning quiz public contract and safe migration tests."""
from types import SimpleNamespace
from uuid import uuid4
import json
from pathlib import Path

import pytest
from app.errors import ServiceError
from app.services.learning_quiz import public_quiz, grade_questions


def _quiz(status):
    question = {"id": "q1", "text": "پرسش", "options": ["یک", "دو", "سه", "چهار"],
                "correct_index": 2, "document_id": str(uuid4()), "chunk_id": str(uuid4()),
                "evidence": "محتوای اختصاصی سند که نباید لو برود"}
    return SimpleNamespace(id=uuid4(), title="آزمون", created_at=None, document_ids=[],
                           questions=[question], status=status, completed_count=1,
                           question_count=2, error_code="invalid_quiz_generation")


def test_generating_hides_partial_questions_and_answer_key():
    public = public_quiz(_quiz("generating"))
    assert public["status"] == "generating"
    assert public["progress"] == {"completed": 1, "total": 2}
    assert public["questions"] == []
    assert public["error_code"] is None
    assert "correct_index" not in json.dumps(public, default=str)


def test_ready_exposes_questions_but_not_answers():
    public = public_quiz(_quiz("ready"))
    assert len(public["questions"]) == 1
    assert public["questions"][0]["text"] == "پرسش"
    assert "correct_index" not in json.dumps(public, default=str)
    assert "evidence" not in json.dumps(public, default=str)


def test_failed_exposes_safe_error_code_not_partial_questions():
    public = public_quiz(_quiz("failed"))
    assert public["questions"] == []
    assert public["error_code"] == "invalid_quiz_generation"


def test_quiz_grading_still_rejects_incomplete_answers():
    with pytest.raises(ServiceError):
        grade_questions(_quiz("ready").questions, {})


def test_async_migration_changes_only_riton_table():
    root = Path(__file__).resolve().parents[1]
    content = (root / "alembic/versions/0003_async_learning_quizzes.py").read_text()
    assert '"rag_learning_quizzes"' in content
    assert '"document_versions"' not in content
    assert '"documents"' not in content
