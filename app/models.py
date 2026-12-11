"""SQLModel table models mapped to the existing PostgreSQL schema.

SQLModel supplies the ORM and session API. PostgreSQL-specific JSONB and pgvector
types remain explicit; Alembic records storage changes.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pgvector.sqlalchemy import VECTOR
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import (
    CheckConstraint,
    DateTime,
    Field,
    Index,
    Integer,
    SQLModel,
    String,
    Text,
    UniqueConstraint,
    func,
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Document(SQLModel, table=True):
    """Source version; storage_path is a relative path under FILE_BASE_URL."""

    __tablename__ = "document_versions"

    id: UUID = Field(primary_key=True)
    storage_path: str = Field(sa_type=Text, nullable=False)
    rag_status: str = Field(default="", sa_type=Text, nullable=False, sa_column_kwargs={"server_default": ""})
    rag_attempts: int = Field(default=0, sa_type=Integer, nullable=False, sa_column_kwargs={"server_default": "0"})
    rag_error: str | None = Field(default=None, sa_type=Text, nullable=True)
    rag_updated_at: datetime = Field(default_factory=_utcnow, sa_type=DateTime(timezone=True), nullable=False, sa_column_kwargs={"server_default": func.now()})
    rag_next_attempt_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True), nullable=True)
    rag_lease_until: datetime | None = Field(default=None, sa_type=DateTime(timezone=True), nullable=True)


# Semantic alias: existing service imports keep working without duplicating ORM tables.
DocumentVersion = Document


class ChunkingState(SQLModel, table=True):
    __tablename__ = "document_chunking_state"

    document_id: UUID = Field(
        primary_key=True,
        foreign_key="document_versions.id",
        ondelete="CASCADE",
        
    )
    generation: UUID = Field(nullable=False)
    source_sha256: str = Field(sa_type=Text, nullable=False)
    pipeline_fingerprint: str = Field(sa_type=String(64), nullable=False)
    document_title: str = Field(sa_type=Text, nullable=False)
    tokenizer: str = Field(sa_type=Text, nullable=False)
    options: dict[str, Any] = Field(sa_type=JSONB, nullable=False)
    parent_count: int = Field(sa_type=Integer, nullable=False)
    child_count: int = Field(sa_type=Integer, nullable=False)
    warnings: list[str] = Field(sa_type=JSONB, nullable=False)
    updated_at: datetime = Field(
        default_factory=_utcnow,
        sa_type=DateTime(timezone=True),
        nullable=False,
        sa_column_kwargs={"server_default": func.now()},
    )


class DocumentChunk(SQLModel, table=True):
    __tablename__ = "document_chunks"
    __table_args__ = (
        CheckConstraint("level IN ('parent', 'child')", name="ck_chunks_level"),
        CheckConstraint("kind IN ('text', 'list', 'table', 'mixed')", name="ck_chunks_kind"),
        CheckConstraint(
            "(level = 'parent' AND parent_id IS NULL) OR (level = 'child' AND parent_id IS NOT NULL)",
            name="ck_chunks_parent",
        ),
        CheckConstraint("token_count > 0", name="ck_chunks_tokens"),
        UniqueConstraint("document_id", "level", "ordinal", name="uq_chunks_order"),
        Index("ix_chunks_document_generation", "document_id", "generation"),
        Index("ix_chunks_parent_id", "parent_id"),
        Index("ix_chunks_content_hash", "content_hash"),
    )

    id: UUID = Field(primary_key=True)
    document_id: UUID = Field(
        foreign_key="document_versions.id",
        ondelete="CASCADE",
        
        nullable=False,
    )
    generation: UUID = Field(nullable=False)
    parent_id: UUID | None = Field(
        default=None,
        foreign_key="document_chunks.id",
        ondelete="CASCADE",
        nullable=True,
    )
    level: str = Field(sa_type=String(10), nullable=False)
    ordinal: int = Field(sa_type=Integer, nullable=False)
    kind: str = Field(sa_type=String(10), nullable=False)
    content: str = Field(sa_type=Text, nullable=False)
    embedding_text: str = Field(sa_type=Text, nullable=False)
    token_count: int = Field(sa_type=Integer, nullable=False)
    content_hash: str = Field(sa_type=String(64), nullable=False)
    section_path: list[str] = Field(sa_type=JSONB, nullable=False)
    source_spans: list[dict[str, Any]] = Field(sa_type=JSONB, nullable=False)
    attributes: dict[str, Any] = Field(
        sa_type=JSONB, nullable=False, sa_column_kwargs={"name": "metadata"}
    )
    created_at: datetime = Field(
        default_factory=_utcnow,
        sa_type=DateTime(timezone=True),
        nullable=False,
        sa_column_kwargs={"server_default": func.now()},
    )


class ChunkEmbedding(SQLModel, table=True):
    """One embedding per child chunk and provider/model namespace."""

    __tablename__ = "document_chunk_embeddings"
    __table_args__ = (
        CheckConstraint("dimensions > 0 AND dimensions <= 16000", name="ck_embeddings_dimensions"),
        Index("ix_embeddings_namespace_document", "namespace", "document_id", "generation"),
    )

    chunk_id: UUID = Field(
        primary_key=True, foreign_key="document_chunks.id", ondelete="CASCADE"
    )
    namespace: str = Field(primary_key=True, sa_type=String(64))
    document_id: UUID = Field(
        foreign_key="document_versions.id", ondelete="CASCADE",  nullable=False
    )
    generation: UUID = Field(nullable=False)
    model: str = Field(sa_type=Text, nullable=False)
    dimensions: int = Field(sa_type=Integer, nullable=False)
    embedding_text_hash: str = Field(sa_type=String(64), nullable=False)
    embedding: list[float] = Field(sa_type=VECTOR(), nullable=False)
    created_at: datetime = Field(
        default_factory=_utcnow,
        sa_type=DateTime(timezone=True),
        nullable=False,
        sa_column_kwargs={"server_default": func.now()},
    )


class ExcelSheet(SQLModel, table=True):
    """A logical tabular region in one worksheet; keep stable column letters."""

    __tablename__ = "excel_sheets"
    __table_args__ = (
        UniqueConstraint("document_id", "sheet_name", "range_ref", name="uq_excel_region"),
        Index("ix_excel_sheets_doc_gen", "document_id", "generation"),
    )

    id: UUID = Field(primary_key=True)
    document_id: UUID = Field(foreign_key="document_versions.id", ondelete="CASCADE", )
    generation: UUID
    sheet_name: str = Field(sa_type=Text)
    sheet_index: int = Field(sa_type=Integer)
    table_name: str | None = Field(default=None, sa_type=Text)
    range_ref: str = Field(sa_type=String(64))
    header_row: int = Field(sa_type=Integer)
    columns: list[dict[str, str]] = Field(sa_type=JSONB)
    merged_ranges: list[str] = Field(sa_type=JSONB)


class ExcelRow(SQLModel, table=True):
    """Cells retain typed data by Excel column letter and formula lineage."""

    __tablename__ = "excel_rows"
    __table_args__ = (Index("ix_excel_rows_doc_gen", "document_id", "generation"),)

    sheet_id: UUID = Field(primary_key=True, foreign_key="excel_sheets.id", ondelete="CASCADE")
    row_number: int = Field(primary_key=True, sa_type=Integer)
    document_id: UUID = Field(foreign_key="document_versions.id", ondelete="CASCADE", )
    generation: UUID
    values: dict[str, Any] = Field(sa_type=JSONB)
    formulas: dict[str, str] = Field(sa_type=JSONB)
    references: list[dict[str, Any]] = Field(sa_type=JSONB)


class ExcelRelation(SQLModel, table=True):
    """Explicit formula reference from a source cell into another sheet."""

    __tablename__ = "excel_relations"
    __table_args__ = (Index("ix_excel_relations_doc_gen", "document_id", "generation"),)

    id: UUID = Field(primary_key=True)
    document_id: UUID = Field(foreign_key="document_versions.id", ondelete="CASCADE", )
    generation: UUID
    source_sheet: str = Field(sa_type=Text)
    source_cell: str = Field(sa_type=String(32))
    target_sheet: str = Field(sa_type=Text)
    target_cell: str = Field(sa_type=String(32))
    formula: str = Field(sa_type=Text)


class Conversation(SQLModel, table=True):
    """A conversation owned by an external, trusted application user identifier."""

    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_owner_updated", "owner_id", "updated_at"),)

    id: UUID = Field(primary_key=True)
    owner_id: str = Field(sa_type=String(128), nullable=False)
    title: str = Field(sa_type=String(256), nullable=False)
    document_ids: list[str] | None = Field(default=None, sa_type=JSONB)
    created_at: datetime = Field(default_factory=_utcnow, sa_type=DateTime(timezone=True), nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, sa_type=DateTime(timezone=True), nullable=False)


class ConversationMessage(SQLModel, table=True):
    """Ordered user/assistant turns, including the evidence used for each assistant turn."""

    __tablename__ = "conversation_messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "sequence", name="uq_conversation_message_sequence"),
        Index("ix_conversation_messages_order", "conversation_id", "sequence"),
    )

    id: UUID = Field(primary_key=True)
    conversation_id: UUID = Field(foreign_key="conversations.id", ondelete="CASCADE", nullable=False)
    sequence: int = Field(sa_type=Integer, nullable=False)
    role: str = Field(sa_type=String(16), nullable=False)
    content: str = Field(sa_type=Text, nullable=False)
    sources: list[dict[str, Any]] = Field(default_factory=list, sa_type=JSONB)
    status: str = Field(sa_type=String(24), nullable=False)
    created_at: datetime = Field(default_factory=_utcnow, sa_type=DateTime(timezone=True), nullable=False)


class CodeFile(SQLModel, table=True):
    __tablename__ = "code_files"
    __table_args__ = (UniqueConstraint('document_id', 'path', name='uq_code_files_doc_path'),)
    id: int | None = Field(default=None, primary_key=True)
    document_id: UUID = Field(foreign_key='document_versions.id', ondelete='CASCADE', )
    generation: UUID
    path: str = Field(sa_type=Text)
    language: str = Field(sa_type=String(32))
    line_count: int
    content: str = Field(sa_type=Text)


class CodeSymbol(SQLModel, table=True):
    __tablename__ = "code_symbols"
    __table_args__ = (Index('ix_code_symbols_doc_name', 'document_id', 'name'),)
    id: int | None = Field(default=None, primary_key=True)
    document_id: UUID = Field(foreign_key='document_versions.id', ondelete='CASCADE', )
    generation: UUID
    path: str = Field(sa_type=Text)
    language: str = Field(sa_type=String(32))
    name: str = Field(sa_type=Text)
    kind: str = Field(sa_type=String(32))
    start_line: int
    end_line: int


class CodeDependency(SQLModel, table=True):
    __tablename__ = "code_dependencies"
    __table_args__ = (Index('ix_code_dependencies_doc_target', 'document_id', 'target'),)
    id: int | None = Field(default=None, primary_key=True)
    document_id: UUID = Field(foreign_key='document_versions.id', ondelete='CASCADE', )
    generation: UUID
    path: str = Field(sa_type=Text)
    source_symbol: str | None = Field(default=None, sa_type=Text)
    kind: str = Field(sa_type=String(16))
    target: str = Field(sa_type=Text)
    line: int


class LearningQuiz(SQLModel, table=True):
    """Riton-owned assessment; answer key is never included in public quiz responses."""

    __tablename__ = "rag_learning_quizzes"
    __table_args__ = (Index("ix_learning_quiz_owner", "owner_id", "created_at"),)

    id: UUID = Field(primary_key=True)
    owner_id: str = Field(sa_type=String(128), nullable=False)
    title: str = Field(sa_type=Text, nullable=False)
    document_ids: list[str] = Field(sa_type=JSONB, nullable=False)
    questions: list[dict[str, Any]] = Field(default_factory=list, sa_type=JSONB, nullable=False)
    status: str = Field(default="ready", sa_type=String(20), nullable=False)
    question_count: int = Field(default=0, sa_type=Integer, nullable=False)
    difficulty: str = Field(default="medium", sa_type=String(20), nullable=False)
    completed_count: int = Field(default=0, sa_type=Integer, nullable=False)
    attempts: int = Field(default=0, sa_type=Integer, nullable=False)
    error_code: str | None = Field(default=None, sa_type=String(100), nullable=True)
    next_attempt_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True), nullable=True)
    lease_until: datetime | None = Field(default=None, sa_type=DateTime(timezone=True), nullable=True)
    worker_token: UUID | None = Field(default=None, nullable=True)
    created_at: datetime = Field(default_factory=_utcnow, sa_type=DateTime(timezone=True), nullable=False)


class LearningQuizAttempt(SQLModel, table=True):
    __tablename__ = "rag_learning_quiz_attempts"
    __table_args__ = (
        UniqueConstraint("quiz_id", "owner_id", name="uq_learning_attempt_owner"),
        Index("ix_learning_attempt_owner", "owner_id", "submitted_at"),
    )

    id: UUID = Field(primary_key=True)
    quiz_id: UUID = Field(foreign_key="rag_learning_quizzes.id", ondelete="CASCADE", nullable=False)
    owner_id: str = Field(sa_type=String(128), nullable=False)
    answers: dict[str, int] = Field(sa_type=JSONB, nullable=False)
    correct_count: int = Field(sa_type=Integer, nullable=False)
    total_count: int = Field(sa_type=Integer, nullable=False)
    score_percent: float = Field(nullable=False)
    submitted_at: datetime = Field(default_factory=_utcnow, sa_type=DateTime(timezone=True), nullable=False)
