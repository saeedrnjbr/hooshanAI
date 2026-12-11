"""Build and atomically persist embeddings for the current child chunks."""

import hashlib
from datetime import UTC, datetime
import math
import struct
from numbers import Real
from typing import Any
from uuid import UUID

from sqlalchemy.exc import DBAPIError
from sqlmodel import Session, delete, select

from app.config import Settings
from app.errors import ServiceError
from app.models import ChunkEmbedding, ChunkingState, Document, DocumentChunk
from app.schemas_ai import EmbeddingRequest, EmbeddingResponse
from app.services.ai import ArvanAI, embedding_namespace


def _text_hash(value: str) -> str:
    # Embedding input includes title/section context, not only the raw chunk body.
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _vector_values(value: Any) -> list[float]:
    """Normalize to the finite, nonzero float32 representation stored by pgvector."""
    if hasattr(value, "tolist"):
        value = value.tolist()
    if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= 16000:
        raise ServiceError("invalid_embedding", "The provider returned an invalid embedding.", 502)
    result: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, Real):
            raise ServiceError(
                "invalid_embedding", "Embedding coordinates must be finite numbers.", 502
            )
        try:
            number = float(item)
            if not math.isfinite(number):
                raise ValueError("nonfinite")
            stored = struct.unpack("!f", struct.pack("!f", number))[0]
        except (OverflowError, ValueError, TypeError) as exc:
            raise ServiceError(
                "invalid_embedding", "Embedding coordinates must fit finite float32 values.", 502
            ) from exc
        if not math.isfinite(stored):
            raise ServiceError(
                "invalid_embedding", "Embedding coordinates must fit finite float32 values.", 502
            )
        result.append(stored)
    if not any(result):
        raise ServiceError(
            "invalid_embedding", "A zero embedding cannot be used for cosine similarity.", 502
        )
    return result


def _dimension_error() -> ServiceError:
    return ServiceError(
        "embedding_dimension_mismatch",
        "Embedding dimensions differ from cached vectors or earlier batches. "
        "Check the configured model and rebuild the document with force=true.",
        502,
    )


def embed_document(
    session: Session,
    document_id: UUID,
    request: EmbeddingRequest,
    settings: Settings,
    *,
    expected_generation: UUID | None = None,
) -> EmbeddingResponse:
    """Embed children only; keep previous vectors intact if any batch fails.

    The document row lock also excludes concurrent re-chunking, so generation,
    source text, and vectors cannot change independently during this operation.
    No vector writes occur until every required provider batch is validated.
    """
    namespace = embedding_namespace(settings)
    try:
        with session.begin():
            document = session.exec(
                select(Document).where(Document.id == document_id).with_for_update(nowait=True)
            ).one_or_none()
            if document is None:
                raise ServiceError("document_not_found", "The document ID does not exist.", 404)
            state = session.get(ChunkingState, document_id, populate_existing=True)
            if state is None:
                raise ServiceError(
                    "document_not_processed", "Chunk this document before creating embeddings.", 404
                )
            if expected_generation is not None and state.generation != expected_generation:
                raise ServiceError(
                    "document_changed",
                    "The document changed between chunking and embedding. Retry indexing.",
                    409,
                )
            children = session.exec(
                select(DocumentChunk)
                .where(
                    DocumentChunk.document_id == document_id,
                    DocumentChunk.generation == state.generation,
                    DocumentChunk.level == "child",
                )
                .order_by(DocumentChunk.ordinal, DocumentChunk.id)
            ).all()
            if not children:
                raise ServiceError(
                    "empty_document", "The current document generation has no child chunks."
                )
            if any(not child.embedding_text.strip() for child in children):
                raise ServiceError("empty_chunk", "A child chunk has no text to embed.")

            existing = {
                row.chunk_id: row
                for row in session.exec(
                    select(ChunkEmbedding).where(
                        ChunkEmbedding.document_id == document_id,
                        ChunkEmbedding.namespace == namespace,
                    )
                ).all()
            }
            hashes = {child.id: _text_hash(child.embedding_text) for child in children}
            vectors: dict[UUID, list[float]] = {}
            reused: dict[UUID, ChunkEmbedding] = {}
            pending: list[DocumentChunk] = []
            dimensions: int | None = None
            for child in children:
                row = existing.get(child.id)
                if (
                    not request.force
                    and row is not None
                    and row.generation == state.generation
                    and row.model == settings.ai_embedding_model
                    and row.embedding_text_hash == hashes[child.id]
                ):
                    vector = _vector_values(row.embedding)
                    if len(vector) != row.dimensions or (
                        dimensions is not None and len(vector) != dimensions
                    ):
                        raise _dimension_error()
                    dimensions = len(vector)
                    vectors[child.id] = vector
                    reused[child.id] = row
                else:
                    pending.append(child)

            if pending:
                with ArvanAI(settings) as provider:
                    for offset in range(0, len(pending), settings.ai_embedding_batch_size):
                        batch = pending[offset : offset + settings.ai_embedding_batch_size]
                        result = provider.embed([child.embedding_text for child in batch])
                        if not isinstance(result, list) or len(result) != len(batch):
                            raise ServiceError(
                                "invalid_embedding_response",
                                "The provider did not return one embedding per input chunk.",
                                502,
                            )
                        for child, value in zip(batch, result, strict=True):
                            vector = _vector_values(value)
                            if dimensions is not None and len(vector) != dimensions:
                                raise _dimension_error()
                            dimensions = len(vector)
                            vectors[child.id] = vector

                # Replace only this provider/model namespace. Other model indexes
                # remain available, and rollback restores all old rows on failure.
                session.exec(
                    delete(ChunkEmbedding).where(
                        ChunkEmbedding.document_id == document_id,
                        ChunkEmbedding.namespace == namespace,
                    )
                )
                session.flush()
                for child in children:
                    values = {
                        "chunk_id": child.id,
                        "namespace": namespace,
                        "document_id": document_id,
                        "generation": state.generation,
                        "model": settings.ai_embedding_model,
                        "dimensions": dimensions,
                        "embedding_text_hash": hashes[child.id],
                        "embedding": vectors[child.id],
                    }
                    if child.id in reused:
                        values["created_at"] = reused[child.id].created_at
                    session.add(ChunkEmbedding(**values))
                session.flush()

            document.rag_status = "ready"
            document.rag_error = None
            document.rag_next_attempt_at = None
            document.rag_lease_until = None
            document.rag_updated_at = datetime.now(UTC)
            session.add(document)
            response = EmbeddingResponse(
                status="completed" if pending else "unchanged",
                document_id=document_id,
                generation=state.generation,
                embedding_model=settings.ai_embedding_model,
                namespace=namespace,
                dimensions=dimensions,
                embedded_count=len(pending),
                reused_count=len(reused),
                total_count=len(children),
            )
        return response
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":
            raise ServiceError(
                "document_busy", "This document is being processed or updated; retry later.", 409
            ) from exc
        raise
