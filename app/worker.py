"""Independent, crash-recoverable PostgreSQL polling worker for document RAG.

Start one or more processes with `uv run python -m app.worker`.
Workers claim jobs transactionally with SKIP LOCKED; provider requests occur
outside the claim transaction. Failed jobs retry with bounded backoff.
"""
import argparse
import logging
import signal
import time
from uuid import UUID
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_
from sqlmodel import Session, select

from app.bootstrap import initialize_database
from app.config import Settings, get_settings
from app.database import get_engine
from app.models import Document
from app.schemas import ChunkRequest
from app.schemas_ai import EmbeddingRequest
from app.services.chunk_documents import process_document
from app.services.embeddings import embed_document
from app.services.quiz_worker import process_one_quiz

logger = logging.getLogger("riton.worker")


def claim_document(settings: Settings, *, now: datetime | None = None) -> tuple[UUID, int] | None:
    """Claim one eligible row, allowing concurrent worker processes safely."""
    now = now or datetime.now(UTC)
    with Session(get_engine()) as session:
        with session.begin():
            job = session.exec(
                select(Document)
                .where(
                    or_(
                        (Document.rag_status.in_(["", "pending"]))
                        & (Document.rag_attempts < settings.rag_max_attempts),
                        (Document.rag_status == "failed")
                        & (Document.rag_next_attempt_at <= now)
                        & (Document.rag_attempts < settings.rag_max_attempts),
                        (Document.rag_status == "processing")
                        & (Document.rag_lease_until <= now),
                    ),
                )
                .order_by(Document.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            ).first()
            if job is None:
                return None
            job.rag_status = "processing"
            job.rag_attempts += 1
            job.rag_error = None
            job.rag_updated_at = now
            job.rag_next_attempt_at = None
            job.rag_lease_until = now + timedelta(seconds=settings.rag_worker_lease_seconds)
            session.add(job)
            return job.id, job.rag_attempts


def record_failure(document_id: UUID, attempt: int, settings: Settings, error: Exception) -> None:
    now = datetime.now(UTC)
    with Session(get_engine()) as session:
        with session.begin():
            document = session.exec(
                select(Document).where(Document.id == document_id).with_for_update()
            ).one_or_none()
            if document is None or document.rag_status != "processing" or document.rag_attempts != attempt:
                return
            document.rag_status = "failed"
            # Never log external URL, filename, provider response, credentials, or full exception.
            document.rag_error = getattr(error, "code", type(error).__name__)[:200]
            document.rag_updated_at = now
            document.rag_lease_until = None
            if attempt < settings.rag_max_attempts:
                delay = min(settings.rag_retry_base_seconds * (2 ** min(attempt - 1, 10)), 86400)
                document.rag_next_attempt_at = now + timedelta(seconds=delay)
            else:
                document.rag_next_attempt_at = None
            session.add(document)


def process_one(settings: Settings) -> bool:
    claim = claim_document(settings)
    if claim is None:
        return False
    document_id, attempt = claim
    logger.info("Processing RAG document id=%s attempt=%s", document_id, attempt)
    try:
        with Session(get_engine(), expire_on_commit=False) as session:
            chunking = process_document(session, document_id, ChunkRequest(), settings)
        with Session(get_engine(), expire_on_commit=False) as session:
            result = embed_document(
                session, document_id, EmbeddingRequest(), settings,
                expected_generation=chunking.generation,
            )
        if result.total_count <= 0 or result.embedded_count + result.reused_count != result.total_count:
            raise RuntimeError("embedding_incomplete")
        logger.info("RAG ready document id=%s children=%s", document_id, result.total_count)
    except Exception as error:
        logger.error("RAG failed document id=%s error_type=%s", document_id, type(error).__name__)
        record_failure(document_id, attempt, settings, error)
    return True


def run() -> None:
    parser = argparse.ArgumentParser(description="Riton RAG PostgreSQL queue worker")
    parser.add_argument("--once", action="store_true", help="Process at most one available document or quiz")
    parser.add_argument("--drain", action="store_true", help="Process all currently available documents, then exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    if not settings.ai_api_key.get_secret_value():
        raise SystemExit("AI_API_KEY must be configured before starting the RAG worker")
    if settings.auto_init_db:
        initialize_database()
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    logger.info("RAG worker polling every %s seconds", settings.rag_poll_interval_seconds)
    try:
        while not stopping:
            # Quiz generation runs outside HTTP and shares this persistent job process.
            processed = process_one_quiz(settings) or process_one(settings)
            if args.once or (args.drain and not processed):
                break
            if not processed:
                time.sleep(settings.rag_poll_interval_seconds)
    finally:
        get_engine().dispose()


if __name__ == "__main__":
    run()
