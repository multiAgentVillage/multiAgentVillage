"""W2 rule input, kept separate from the B-owned base decision contract."""
from typing import Literal

from pydantic import Field, model_validator

from app.domain.configuration import PositionConfig
from app.domain.contract_types import ContractModel, Identifier, NonNegativeInt, PositiveInt
from app.domain.decisions import DecisionContext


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

    @model_validator(mode="after")
    def validate_duration(self):
        if self.ends_at_ms - self.started_at_ms != sum(segment.duration_ms for segment in self.segments):
            raise ValueError("Action times must match its route segment durations")
        return self


class W2RuleContext(DecisionContext):
    """A can supply this subtype immediately; B may extend its base compatibly."""

    sim_time_ms: NonNegativeInt = 0
    context_event_seq: NonNegativeInt = 0
    location_id: Identifier | None = None
    current_action: CurrentMoveAction | None = None
    schedule: tuple[RuleScheduleItem, ...] = ()
    completed_schedule_ids: tuple[Identifier, ...] = ()
    known_locations: tuple[KnownLocation, ...] = ()
    resource_revisions: tuple[tuple[Identifier, NonNegativeInt], ...] = ()
