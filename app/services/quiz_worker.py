"""PostgreSQL-backed, lease-owned, resumable quiz generation queue."""
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import or_
from sqlmodel import Session, select

from app.config import Settings
from app.database import get_engine
from app.models import LearningQuiz
from app.services.learning_quiz import generate_quiz_batch

logger = logging.getLogger("riton.quiz_worker")


def claim_quiz(settings: Settings) -> tuple[UUID, UUID] | None:
    now = datetime.now(UTC)
    with Session(get_engine()) as session:
        with session.begin():
            job = session.exec(
                select(LearningQuiz).where(
                    or_(
                        (LearningQuiz.status == "generating")
                        & (LearningQuiz.next_attempt_at.is_(None) | (LearningQuiz.next_attempt_at <= now))
                        & (LearningQuiz.lease_until.is_(None) | (LearningQuiz.lease_until <= now)),
                        (LearningQuiz.status == "failed")
                        & (LearningQuiz.attempts < settings.rag_max_attempts)
                        & (LearningQuiz.next_attempt_at.is_not(None))
                        & (LearningQuiz.next_attempt_at <= now),
                    ),
                    LearningQuiz.attempts < settings.rag_max_attempts,
                ).order_by(LearningQuiz.created_at)
                .with_for_update(skip_locked=True).limit(1)
            ).first()
            if job is None:
                return None
            token = uuid4()
            job.worker_token = token
            job.attempts += 1
            job.status = "generating"
            job.error_code = None
            job.next_attempt_at = None
            job.lease_until = now + timedelta(seconds=settings.quiz_worker_lease_seconds)
            session.add(job)
            return job.id, token


def _renew_and_save(quiz_id: UUID, token: UUID, questions: list[dict], settings: Settings) -> bool:
    with Session(get_engine()) as session:
        with session.begin():
            job = session.exec(select(LearningQuiz).where(LearningQuiz.id == quiz_id).with_for_update()).one_or_none()
            if job is None or job.status != "generating" or job.worker_token != token:
                return False
            # Do not let a worker with an expired lease append answers after takeover.
            if job.lease_until is None or job.lease_until <= datetime.now(UTC):
                return False
            updated = [*job.questions, *questions]
            if len(updated) > job.question_count:
                raise RuntimeError("quiz_question_overflow")
            job.questions = updated
            job.completed_count = len(updated)
            if len(updated) == job.question_count:
                job.status = "ready"
                job.lease_until = None
                job.worker_token = None
            else:
                job.lease_until = datetime.now(UTC) + timedelta(seconds=settings.quiz_worker_lease_seconds)
            session.add(job)
            return True


def _record_error(quiz_id: UUID, token: UUID, error: Exception, settings: Settings) -> None:
    with Session(get_engine()) as session:
        with session.begin():
            job = session.exec(select(LearningQuiz).where(LearningQuiz.id == quiz_id).with_for_update()).one_or_none()
            if job is None or job.worker_token != token or job.status != "generating":
                return
            job.status = "failed"
            job.error_code = str(getattr(error, "code", type(error).__name__))[:100]
            job.lease_until = None
            job.worker_token = None
            if job.attempts < settings.rag_max_attempts:
                backoff = min(settings.rag_retry_base_seconds * (2 ** min(job.attempts - 1, 10)), 86400)
                job.next_attempt_at = datetime.now(UTC) + timedelta(seconds=backoff)
            else:
                job.next_attempt_at = None
            session.add(job)


def process_one_quiz(settings: Settings) -> bool:
    claim = claim_quiz(settings)
    if claim is None:
        return False
    quiz_id, token = claim
    logger.info("Generating quiz id=%s", quiz_id)
    try:
        while True:
            with Session(get_engine(), expire_on_commit=False) as session:
                job = session.get(LearningQuiz, quiz_id)
                if job is None or job.worker_token != token or job.status != "generating":
                    return True
                if job.lease_until is None or job.lease_until <= datetime.now(UTC):
                    return True
                if job.completed_count >= job.question_count:
                    if not _renew_and_save(quiz_id, token, [], settings):
                        return True
                    break
                questions = generate_quiz_batch(session, job, settings)
                if not questions:
                    raise RuntimeError("quiz_generation_incomplete")
            if not _renew_and_save(quiz_id, token, questions, settings):
                logger.warning("Quiz lease lost id=%s; discarding stale AI output", quiz_id)
                return True
            with Session(get_engine()) as session:
                current = session.get(LearningQuiz, quiz_id)
                if current is None or current.status == "ready":
                    break
        logger.info("Quiz ready id=%s", quiz_id)
    except Exception as exc:
        logger.warning("Quiz generation failed id=%s error_type=%s", quiz_id, type(exc).__name__)
        _record_error(quiz_id, token, exc, settings)
    return True
