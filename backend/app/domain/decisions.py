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
    is_open: StrictBool = True
    arena_id: StrictStr | None = None


class NearbyAgentView(ContractModel):
    agent_id: Identifier
    name: StrictStr
    status: Literal["idle", "waiting", "in_activity", "moving", "talking"]
    activity_description: StrictStr | None = None
    distance_tiles: float


class ConversationTurnView(ContractModel):
    speaker: StrictStr
    message: StrictStr


class ActiveConversationView(ContractModel):
    conversation_id: Identifier
    partner_agent_id: Identifier
    partner_name: StrictStr
    turn: NonNegativeInt
    max_turns: PositiveInt
    history: tuple[ConversationTurnView, ...] = ()


class MemoryRefView(ContractModel):
    memory_id: Identifier
    sim_time_ms: NonNegativeInt
    content: StrictStr
    importance: NonNegativeInt
    is_new: StrictBool = False


class KnownActivityView(ContractModel):
    activity_id: Identifier
    name: StrictStr
    location_id: Identifier
    location_name: StrictStr
    arena_id: StrictStr | None = None
    starts_at_ms: NonNegativeInt
    ends_at_ms: NonNegativeInt
    status: StrictStr = "scheduled"


class MemoryImportanceUpdate(ContractModel):
    memory_id: Identifier
    importance: int = Field(strict=True, ge=1, le=10)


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
    # --- Stage 3 optional cognition/perception context (defaults keep W2 compatibility) ---
    agent_name: StrictStr = ""
    biography: StrictStr = ""
    interests: tuple[StrictStr, ...] = ()
    goals: tuple[StrictStr, ...] = ()
    relationships: dict[StrictStr, StrictStr] = Field(default_factory=dict)
    location_name: StrictStr | None = None
    arena_id: StrictStr | None = None
    arena_name: StrictStr | None = None
    tile: tuple[int, int] | None = None
    nearby_agents: tuple[NearbyAgentView, ...] = ()
    nearby_notes: tuple[StrictStr, ...] = ()
    known_activities: tuple[KnownActivityView, ...] = ()
    active_conversation: ActiveConversationView | None = None
    retrieved_memories: tuple[MemoryRefView, ...] = ()
    trigger_event_type: StrictStr | None = None
    trigger_event_id: Identifier | None = None
    trigger_summary: StrictStr | None = None
    simulation_mode: Literal["rule", "hybrid"] = "rule"
    agent_tier: Literal["core", "background"] = "core"
    dialogue_max_turns: PositiveInt = 4
    dialogue_max_message_chars: PositiveInt = 160
    max_input_tokens_per_call: PositiveInt = 3000
    max_output_tokens_per_call: PositiveInt = 400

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
