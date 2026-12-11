"""Persist crash-recoverable quiz generation state; no external tables touched."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0003_async_learning_quizzes"
down_revision = "0002_learning_quizzes"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("rag_learning_quizzes", sa.Column("status", sa.String(20), nullable=False, server_default="ready"))
    op.add_column("rag_learning_quizzes", sa.Column("question_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("rag_learning_quizzes", sa.Column("difficulty", sa.String(20), nullable=False, server_default="medium"))
    op.add_column("rag_learning_quizzes", sa.Column("completed_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("rag_learning_quizzes", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("rag_learning_quizzes", sa.Column("error_code", sa.String(100), nullable=True))
    op.add_column("rag_learning_quizzes", sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("rag_learning_quizzes", sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("rag_learning_quizzes", sa.Column("worker_token", UUID(as_uuid=True), nullable=True))
    op.create_index("ix_learning_quiz_queue", "rag_learning_quizzes", ["status", "next_attempt_at", "lease_until"])
    op.execute("UPDATE rag_learning_quizzes SET question_count = jsonb_array_length(questions), completed_count = jsonb_array_length(questions)")


def downgrade():
    op.drop_index("ix_learning_quiz_queue", table_name="rag_learning_quizzes")
    for col in ("worker_token", "lease_until", "next_attempt_at", "error_code", "attempts", "completed_count", "difficulty", "question_count", "status"):
        op.drop_column("rag_learning_quizzes", col)
