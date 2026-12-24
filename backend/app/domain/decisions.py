"""Validated strategy input/output; no perception or decision algorithms."""
from enum import StrEnum
from typing import Literal

from pydantic import Field, StrictBool, StrictStr, model_validator

from app.domain.world_objects import ObjectSettings, ObjectView
from app.domain.campus_clock import CampusClock, MealHours
from app.domain.configuration import BoundedId, PositionConfig
from app.domain.contract_types import ContractModel, Identifier, NonNegativeInt, PositiveInt


ActivityKind = Literal["sleep", "rest", "meal", "wash", "study", "work", "leisure", "other"]


class ActionType(StrEnum):
    PICK_UP = "PICK_UP"
    PLACE = "PLACE"
    MOVE = "MOVE"
    TALK = "TALK"
    WAIT = "WAIT"
    JOIN_ACTIVITY = "JOIN_ACTIVITY"


class RuleScheduleItem(ContractModel):
    schedule_id: Identifier
    at_sim_time_ms: NonNegativeInt
    target_location_id: Identifier
    description: StrictStr = ""
    priority: Literal["high", "normal", "low"] = "normal"
    source: Literal["initial", "plan", "adjusted"] = "initial"


class ScheduleUpdate(ContractModel):
    op: Literal["add", "update", "cancel"]
    schedule_id: BoundedId | None = None
    at_sim_time_ms: NonNegativeInt | None = None
    target_location_id: BoundedId | None = None
    description: StrictStr | None = None
    priority: Literal["high", "normal", "low"] | None = None
    source: Literal["plan", "adjusted"] = "adjusted"


class OngoingStationaryAction(ContractModel):
    activity_kind: ActivityKind | None = None
    action_id: Identifier
    type: Literal["WAIT", "JOIN_ACTIVITY"]
    description: StrictStr | None = None
    emoji: StrictStr | None = None
    started_at_ms: NonNegativeInt
    ends_at_ms: NonNegativeInt
    activity_id: Identifier | None = None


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
    hosting: bool = False


class ConversationTurnView(ContractModel):
    speaker: StrictStr
    message: StrictStr
    source_event_id: Identifier | None = None


class ActiveConversationView(ContractModel):
    conversation_id: Identifier
    partner_agent_id: Identifier
    partner_name: StrictStr
    turn: NonNegativeInt
    max_turns: PositiveInt
    history: tuple[ConversationTurnView, ...] = ()


class MemoryRefView(ContractModel):
    topics: tuple[str, ...] = ()
    seq: int = 0
    memory_id: Identifier
    source_event_id: Identifier | None = None
    sim_time_ms: NonNegativeInt
    content: StrictStr
    importance: NonNegativeInt
    is_new: StrictBool = False


class KnownActivityView(ContractModel):
    activity_type: Literal["hosted", "open"] | None = None
    description: StrictStr | None = None
    host_agent_id: Identifier | None = None
    host_name: StrictStr | None = None
    places: tuple[str, ...] = ()
    remaining_opportunities: NonNegativeInt = 0
    previous_speeches: tuple[str, ...] = ()
    opportunity_index: PositiveInt | None = None
    transition_version: NonNegativeInt = 0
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
    from_location_id: Identifier | None
    to_location_id: Identifier | None
    segments: tuple[ActionSegment, ...] = Field(min_length=1)
    started_at_ms: NonNegativeInt
    ends_at_ms: NonNegativeInt
    replaces_action_id: Identifier | None = None

    @model_validator(mode="after")
    def validate_duration(self):
        if self.ends_at_ms - self.started_at_ms != sum(segment.duration_ms for segment in self.segments):
            raise ValueError("Action times must match its route segment durations")
        return self


class PersonalNote(ContractModel):
    item_id: str
    kind: str
    text: str
    refs: tuple[str, ...] = ()
    due_ms: int | None = None
    at_ms: int | None = None
    status: str = "active"
    peer: str | None = None
    place: str | None = None
    seq: int = 0


class PersonalContext(ContractModel):
    interruption: MemoryRefView | None = None
    turns: tuple[tuple[str, str], ...] = ()
    notes: tuple[PersonalNote, ...] = ()
    evidence: tuple[MemoryRefView, ...] = ()
    feedback: tuple[str, ...] = ()
    conserve: bool = False


class DecisionContext(ContractModel):
    cognition: PersonalContext | None = None
    run_id: Identifier
    agent_id: Identifier
    run_epoch: NonNegativeInt
    agent_plan_version: NonNegativeInt
    visible_facts: tuple[StrictStr, ...]
    model_allowed: StrictBool
    personal_preset: StrictStr | None = Field(default=None, exclude=True)
    sim_time_ms: NonNegativeInt = 0
    context_event_seq: NonNegativeInt = 0
    location_id: Identifier | None = None
    current_action: CurrentMoveAction | None = None
    ongoing_action: OngoingStationaryAction | None = None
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
    object_settings: ObjectSettings | None = None
    world_objects: tuple[ObjectView, ...] = ()
    nearby_notes: tuple[StrictStr, ...] = ()
    arena_environment_info: tuple[StrictStr, ...] = ()
    known_activities: tuple[KnownActivityView, ...] = ()
    active_conversation: ActiveConversationView | None = None
    retrieved_memories: tuple[MemoryRefView, ...] = ()
    trigger_event_type: StrictStr | None = None
    trigger_event_id: Identifier | None = None
    trigger_summary: StrictStr | None = None
    simulation_mode: Literal["rule", "hybrid"] = "rule"
    player_id: Identifier | None = None
    agent_tier: Literal["core", "background"] = "core"
    dialogue_max_turns: PositiveInt = 4
    dialogue_max_message_chars: PositiveInt = 160
    max_input_tokens_per_call: PositiveInt = 3000
    max_output_tokens_per_call: PositiveInt = 400

    campus_clock: CampusClock | None = None
    meal_hours: MealHours | None = None
    map_id: str | None = None
    initial_location_id: str | None = None
    seed: int = 0
    last_routine_step: str | None = None
    missed_until_ms: NonNegativeInt | None = None
    planning_attempts: int = 0
    planning_ready_at: int = 0
    daily_plan_done: bool = False
    consecutive_failures: int = 0
    probe_at: int = 0
    wake_reasons: tuple[str, ...] = ()
    budget_exhausted: bool = False

    @property
    def speech_task(self) -> KnownActivityView | None:
        current = self.ongoing_action
        if (not self.campus_clock or not self.host_speech_due or not current
                or self.trigger_event_type != "Reevaluation" or self.active_conversation or self.current_action
                or self.wake_reasons != (f"speech:{current.activity_id}",)
                or current.ends_at_ms <= self.sim_time_ms
                or any(s.at_sim_time_ms <= self.sim_time_ms for s in self.pending_schedules())):
            return None
        return next((a for a in self.known_activities if a.activity_id == current.activity_id
                     and a.location_id == self.location_id and a.starts_at_ms <= self.sim_time_ms
                     and self.sim_time_ms + self.campus_clock.duration(10) <= a.ends_at_ms
                     and a.opportunity_index in (2, 3, 4)), None)

    @property
    def host_speech_due(self) -> bool:
        current = self.ongoing_action
        return bool(current and current.type == "JOIN_ACTIVITY" and any(
            a.activity_id == current.activity_id and a.host_agent_id == self.agent_id
            and a.status == "active" and a.opportunity_index is not None
            for a in self.known_activities
        ))

    def pending_schedules(self, excluding: str | None = None) -> tuple[RuleScheduleItem, ...]:
        handled = {*self.completed_schedule_ids, *self.superseded_schedule_ids, self.active_schedule_id, excluding}
        return tuple(sorted(
            (item for item in self.schedule if item.schedule_id not in handled),
            key=lambda item: (item.at_sim_time_ms, item.schedule_id),
        ))

    def future_schedules(self, excluding: str | None = None) -> tuple[RuleScheduleItem, ...]:
        return tuple(
            item for item in self.pending_schedules(excluding=excluding)
            if item.at_sim_time_ms > self.sim_time_ms
        )

    def next_schedule(self, excluding: str | None = None) -> RuleScheduleItem | None:
        pending = self.pending_schedules(excluding=excluding)
        return pending[0] if pending else None


class PlayerObject(ContractModel):
    name: StrictStr = Field(min_length=1, max_length=40)
    description: StrictStr = Field(default="", max_length=240)
    portable: StrictBool = True
    visibility: Literal["public", "room"] = "public"


class ActionProposal(ContractModel):
    # Carried to the job store only. Never serialize private annotations into the world command.
    personal_notes: tuple[PersonalNote, ...] = Field(default=(), exclude=True)
    agent_id: Identifier
    action: ActionType
    target: Identifier | None
    object_version: PositiveInt | None = None
    hide: StrictBool = False
    source: Literal["model", "rule", "human"]
    target_tile: tuple[NonNegativeInt, NonNegativeInt] | None = None
    new_object: PlayerObject | None = None
    summary: StrictStr
    memory_refs: tuple[Identifier, ...] = ()
    # --- v3 optional fields (defaults preserve full W2 compatibility) ---
    message: StrictStr | None = None
    end_conversation: StrictBool = False
    aloud: StrictBool = False
    speech_outcome: StrictStr | None = None
    # Proposal-only provenance for rechecking admission. Never part of a running WAIT.
    deferred_join: Identifier | None = None
    release_turn: PositiveInt | None = None
    release_partner: Identifier | None = None
    opportunity_index: PositiveInt | None = None
    transition_version: NonNegativeInt | None = None
    observed_at_ms: NonNegativeInt | None = None
    conversation_id: BoundedId | None = None
    activity_description: StrictStr | None = None
    emoji: StrictStr | None = None
    duration_ms: PositiveInt | None = None
    until_sim_time_ms: PositiveInt | None = None
    activity_kind: ActivityKind | None = None
    continue_current: Identifier | None = None
    routine_step: str | None = None
    location_note: StrictStr | None = None
    # --- Stage 3.5 optional dynamic schedule updates (defaults preserve W2/rule compatibility) ---
    schedule_updates: tuple[ScheduleUpdate, ...] = ()
