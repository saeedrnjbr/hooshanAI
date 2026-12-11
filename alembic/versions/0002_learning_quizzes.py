"""Riton-owned document-grounded learning quiz tables only.

Revision ID: 0002_learning_quizzes
Revises: 0001_riton_rag_only
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0002_learning_quizzes"
down_revision = "0001_riton_rag_only"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "rag_learning_quizzes",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("document_ids", JSONB(), nullable=False),
        sa.Column("questions", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_learning_quiz_owner", "rag_learning_quizzes", ["owner_id", "created_at"])
    op.create_table(
        "rag_learning_quiz_attempts",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("quiz_id", UUID(as_uuid=True), sa.ForeignKey("rag_learning_quizzes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("answers", JSONB(), nullable=False),
        sa.Column("correct_count", sa.Integer(), nullable=False),
        sa.Column("total_count", sa.Integer(), nullable=False),
        sa.Column("score_percent", sa.Float(), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("quiz_id", "owner_id", name="uq_learning_attempt_owner"),
    )
    op.create_index("ix_learning_attempt_owner", "rag_learning_quiz_attempts", ["owner_id", "submitted_at"])


def downgrade():
    op.drop_index("ix_learning_attempt_owner", table_name="rag_learning_quiz_attempts")
    op.drop_table("rag_learning_quiz_attempts")
    op.drop_index("ix_learning_quiz_owner", table_name="rag_learning_quizzes")
    op.drop_table("rag_learning_quizzes")
