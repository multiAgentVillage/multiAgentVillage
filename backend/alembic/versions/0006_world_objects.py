"""Run-local world inventory and object event vocabulary."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0006_world_objects"
down_revision = "0005_memory_embeddings"
branch_labels = None
depends_on = None

EVENT_TYPES = (
    "ConfigValidated",
    "RunStarted", "RunPaused", "RunResumed", "RunStopped", "NoticePublished",
    "LocationClosed", "ActivityTimeChanged", "AgentObserved", "DecisionRequested",
    "DecisionRecorded", "ActionStarted", "ActionCompleted", "AgentArrived",
    "MessageDelivered", "ActionInterrupted", "ActionRejected",
)
COMMAND_TYPES = (
    "ValidateConfig", "StartRun", "PauseRun", "ResumeRun", "StopRun",
    "PublishNotice", "CloseLocation", "ChangeActivityTime", "ProposeAction",
    "CompleteAction",
)


def _allowed_values(column: str, values: tuple[str, ...]) -> str:
    """Build CHECK SQL only from the static internal enum values above."""
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


def _replace_check(table, types):
    name = f"ck_{table}_type"
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, _allowed_values("type", types))


def upgrade():
    op.add_column("runs", sa.Column(
        "world_objects", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb"),
    ))
    _replace_check("commands", COMMAND_TYPES + ("PlaceObject", "RemoveObject"))
    _replace_check("events", EVENT_TYPES + ("ObjectPlaced", "ObjectMoved", "ObjectObserved", "ObjectRemoved"))


def downgrade():
    # Refuse to delete or rewrite historical commands/events to force a downgrade.
    _replace_check("events", EVENT_TYPES)
    _replace_check("commands", COMMAND_TYPES)
    op.drop_column("runs", "world_objects")
