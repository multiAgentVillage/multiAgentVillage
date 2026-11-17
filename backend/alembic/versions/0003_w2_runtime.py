"""W2 event and immutable experiment creation intent metadata.

Revision ID: 0003_w2_runtime
Revises: 0002_core_schema
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_w2_runtime"
down_revision = "0002_core_schema"
branch_labels = None
depends_on = None

_OLD = (
    "RunStarted", "RunPaused", "RunResumed", "RunStopped", "NoticePublished",
    "LocationClosed", "ActivityTimeChanged", "AgentObserved", "DecisionRequested",
    "DecisionRecorded", "ActionStarted", "AgentArrived", "MessageDelivered",
    "ActionInterrupted", "ActionRejected",
)


def _check(values):
    return "type IN (" + ",".join(repr(value) for value in values) + ")"


def upgrade():
    op.add_column("experiments", sa.Column("creation_intent_hash", sa.String(64), nullable=True))
    op.drop_constraint("ck_events_type", "events", type_="check")
    op.create_check_constraint("ck_events_type", "events", _check(_OLD + ("ConfigValidated",)))


def downgrade():
    # Refuse rather than erase durable W2 facts if the old contract cannot read them.
    op.drop_constraint("ck_events_type", "events", type_="check")
    op.create_check_constraint("ck_events_type", "events", _check(_OLD))
    op.drop_column("experiments", "creation_intent_hash")
