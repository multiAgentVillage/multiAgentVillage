"""Add the pgvector extension and an unconstrained-dimension vector column to memories.

Dimension is intentionally left unconstrained so the deployment may switch
embedding models (and thus vector width) without rewriting the column; the
existing ``embedding_model`` discriminator already invalidates stale vectors.
No HNSW/IVFFlat index is created because pgvector requires a fixed dimension
for those index types.

Revision ID: 0006_memory_vectors
Revises: 0005_memory_embeddings
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

revision: str = "0006_memory_vectors"
down_revision: str | None = "0005_memory_embeddings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.add_column(
        "memories",
        sa.Column("embedding_vector", Vector, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("memories", "embedding_vector")
    # Deliberately leave the ``vector`` extension installed: it may be shared by
    # other objects, and dropping it requires CASCADE which risks unrelated data.
