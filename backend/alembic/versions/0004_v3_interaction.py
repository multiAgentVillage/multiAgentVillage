"""v3 interaction event (ActionCompleted) and 25-agent auxiliary query indexes.

Revision ID: 0004_v3_interaction
Revises: 0003_w2_runtime
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0004_v3_interaction"
down_revision: str | None = "0003_w2_runtime"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_EVENT_TYPES = (
    "RunStarted", "RunPaused", "RunResumed", "RunStopped", "NoticePublished",
    "LocationClosed", "ActivityTimeChanged", "AgentObserved", "DecisionRequested",
    "DecisionRecorded", "ActionStarted", "AgentArrived", "MessageDelivered",
    "ActionInterrupted", "ActionRejected", "ConfigValidated",
)

_NEW_EVENT_TYPES = _OLD_EVENT_TYPES + ("ActionCompleted",)


def _check(values: tuple[str, ...]) -> str:
    return "type IN (" + ", ".join(repr(value) for value in values) + ")"


def upgrade() -> None:
    op.drop_constraint("ck_events_type", "events", type_="check")
    op.create_check_constraint("ck_events_type", "events", _check(_NEW_EVENT_TYPES))
    op.create_index("ix_decision_jobs_run_status", "decision_jobs", ["run_id", "status"], unique=False)
    op.create_index(
        "ix_memories_agent_importance", "memories", ["run_id", "agent_id", "importance"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_memories_agent_importance", table_name="memories")
    op.drop_index("ix_decision_jobs_run_status", table_name="decision_jobs")
    op.drop_constraint("ck_events_type", "events", type_="check")
    op.create_check_constraint("ck_events_type", "events", _check(_OLD_EVENT_TYPES))
