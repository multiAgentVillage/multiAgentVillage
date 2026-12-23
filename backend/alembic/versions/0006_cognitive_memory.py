"""Append-only personal cognition projections, separate from the world."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006_cognitive_memory"
down_revision = "0005_memory_embeddings"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "cognitive_entries",
        sa.Column("run_id", sa.String(128), primary_key=True),
        sa.Column("agent_id", sa.String(128), primary_key=True),
        sa.Column("item_id", sa.String(180), primary_key=True),
        sa.Column("seq", sa.BigInteger, primary_key=True),
        sa.Column("event_id", sa.String(128), nullable=False),
        sa.Column("sim_time_ms", sa.BigInteger, nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("due_ms", sa.BigInteger),
        sa.Column("data", JSONB, nullable=False),
        sa.ForeignKeyConstraint(["run_id", "agent_id"], ["agent_states.run_id", "agent_states.agent_id"],
                                name="fk_cognition_actor"),
        sa.ForeignKeyConstraint(["run_id", "event_id"], ["events.run_id", "events.event_id"],
                                name="fk_cognition_event"),
        sa.CheckConstraint("seq > 0 AND sim_time_ms >= 0", name="ck_cognition_time"),
    )
    op.create_index("ix_cognition_history", "cognitive_entries", ["run_id", "agent_id", "kind", "seq"])
    op.create_index("ix_cognition_due", "cognitive_entries", ["run_id", "due_ms"],
                    postgresql_where=sa.text("due_ms IS NOT NULL"))


def downgrade():
    op.drop_table("cognitive_entries")
