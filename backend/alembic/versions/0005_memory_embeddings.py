"""Add nullable embedding vector and embedding_model columns to memories.

Revision ID: 0005_memory_embeddings
Revises: 0004_v3_interaction
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0005_memory_embeddings"
down_revision: str | None = "0004_v3_interaction"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "memories",
        sa.Column("embedding", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "memories",
        sa.Column("embedding_model", sa.String(length=200), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("memories", "embedding_model")
    op.drop_column("memories", "embedding")
