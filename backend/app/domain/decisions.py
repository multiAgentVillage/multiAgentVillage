"""Validated strategy input/output; no perception or decision algorithms."""
from enum import StrEnum
from typing import Literal

from pydantic import Field, StrictBool, StrictStr, model_validator

from app.domain.configuration import BoundedId, PositionConfig
from app.domain.contract_types import ContractModel, Identifier, NonNegativeInt, PositiveInt


class ActionType(StrEnum):
    MOVE = "MOVE"
    TALK = "TALK"
    WAIT = "WAIT"
    JOIN_ACTIVITY = "JOIN_ACTIVITY"


class RuleScheduleItem(ContractModel):
    schedule_id: Identifier
    at_sim_time_ms: NonNegativeInt
    target_location_id: Identifier


class KnownLocation(ContractModel):
    location_id: Identifier
    name: Identifier
    position: PositionConfig


class ActionSegment(ContractModel):
    route_id: Identifier
    path: tuple[PositionConfig, ...] = Field(min_length=2)
    duration_ms: PositiveInt


class CurrentMoveAction(ContractModel):
    action_id: Identifier
    type: Literal["MOVE"] = "MOVE"
    from_location_id: Identifier
    to_location_id: Identifier
    segments: tuple[ActionSegment, ...] = Field(min_length=1)
    started_at_ms: NonNegativeInt
    ends_at_ms: NonNegativeInt
    replaces_action_id: Identifier | None = None

    @model_validator(mode="after")
    def validate_duration(self):
        if self.ends_at_ms - self.started_at_ms != sum(segment.duration_ms for segment in self.segments):
            raise ValueError("Action times must match its route segment durations")
        return self


class DecisionContext(ContractModel):
    run_id: Identifier
    agent_id: Identifier
    run_epoch: NonNegativeInt
    agent_plan_version: NonNegativeInt
    visible_facts: tuple[StrictStr, ...]
    model_allowed: StrictBool
    sim_time_ms: NonNegativeInt = 0
    context_event_seq: NonNegativeInt = 0
    location_id: Identifier | None = None
    current_action: CurrentMoveAction | None = None
    schedule: tuple[RuleScheduleItem, ...] = ()
    completed_schedule_ids: tuple[Identifier, ...] = ()
    superseded_schedule_ids: tuple[Identifier, ...] = ()
    active_schedule_id: Identifier | None = None
    known_locations: tuple[KnownLocation, ...] = ()
    resource_revisions: tuple[tuple[Identifier, NonNegativeInt], ...] = ()

    def next_schedule(self, excluding: str | None = None) -> RuleScheduleItem | None:
        handled = {*self.completed_schedule_ids, *self.superseded_schedule_ids, self.active_schedule_id, excluding}
        return min(
            (item for item in self.schedule if item.schedule_id not in handled),
            key=lambda item: (item.at_sim_time_ms, item.schedule_id),
            default=None,
        )


class ActionProposal(ContractModel):
    agent_id: Identifier
    action: ActionType
    target: Identifier | None
    source: Literal["model", "rule"]
    summary: StrictStr
    memory_refs: tuple[Identifier, ...] = ()
    # --- v3 optional fields (defaults preserve full W2 compatibility) ---
    message: StrictStr | None = None
    end_conversation: StrictBool = False
    conversation_id: BoundedId | None = None
    activity_description: StrictStr | None = None
    emoji: StrictStr | None = None
    duration_ms: PositiveInt | None = None
    location_note: StrictStr | None = None
