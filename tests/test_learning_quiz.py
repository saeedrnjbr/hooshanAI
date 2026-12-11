"""No network needed: quiz-answer grading and grounding contracts."""
import json
from uuid import UUID
from types import SimpleNamespace

import pytest

from app.errors import ServiceError
from app.services.learning_quiz import QuizCreate, _parse_questions, grade_questions, public_quiz

DOC = UUID('00106adb-ad9a-490e-a6bc-8649f9475263')


def sample_question():
    return {
        'id': 'q1', 'text': 'سؤال؟', 'options': ['الف','ب','ج','د'],
        'correct_index': 1, 'document_id': str(DOC), 'chunk_id': 'chunk-1',
        'evidence': 'این قطعه‌ای از سند معتبر است',
    }


def test_grading_is_deterministic():
    result = grade_questions([sample_question()], {'q1': 1})
    assert result['score_percent'] == 100
    assert result['correct_count'] == 1
    result = grade_questions([sample_question()], {'q1': 0})
    assert result['score_percent'] == 0


@pytest.mark.parametrize('answers', [{}, {'q1': 4}, {'q1': -1}, {'q1': True}, {'q1': 1, 'q2': 2}])
def test_invalid_answers_rejected(answers):
    with pytest.raises(ServiceError):
        grade_questions([sample_question()], answers)


def test_quiz_never_leaks_keys():
    response = public_quiz(SimpleNamespace(
        id=DOC, owner_id='owner', title='آزمون', document_ids=[str(DOC)],
        created_at=None, questions=[sample_question()],
    ))
    assert 'correct_index' not in json.dumps(response, ensure_ascii=False)
    assert 'evidence' not in json.dumps(response, ensure_ascii=False)


def test_grounded_generation():
    question = {'question': 'در سند چه آمده؟', 'options': ['الف','ب','ج','د'],
                'correct_index': 2, 'chunk_id': 'chunk-1',
                'evidence': 'این قطعه‌ای از سند معتبر است'}
    parsed = _parse_questions(json.dumps([question], ensure_ascii=False), 1,
                              {'chunk-1': 'متن اول. این قطعه‌ای از سند معتبر است.'}, DOC)
    assert parsed[0]['correct_index'] == 2
    question['evidence'] = 'شاهد جعلی در متن نیست'
    with pytest.raises(ServiceError):
        _parse_questions(json.dumps([question], ensure_ascii=False), 1,
                         {'chunk-1': 'متن اول. این قطعه‌ای از سند معتبر است.'}, DOC)


def test_quiz_request_validates_doc_coverage():
    with pytest.raises(ValueError):
        QuizCreate(document_ids=[DOC, UUID('01a25a84-0b1c-7ebc-b118-c4cec034181e')], question_count=1)
