"""Read DTOs and query port for the workbench and zero-LLM replay."""
from datetime import datetime, timezone
from typing import Literal, Protocol

from pydantic import Field

from app.domain.world_objects import ObjectSettings, ObjectView
from app.application.decision_service import DecisionStatus, RuleStatus
from app.domain.commands import CommandReceipt
from app.domain.configuration import ActivityConfig, PositionConfig, RouteConfig
from app.domain.campus_clock import CampusClock
from app.domain.contract_types import (
    ContractModel,
    Identifier,
    NonNegativeInt,
    PositiveInt,
    UtcTimestamp,
)
from app.domain.events import DomainEvent
from app.domain.rule_context import CurrentMoveAction
from app.domain.run_states import RunStatus


class RunSummary(ContractModel):
    run_id: Identifier
    experiment_id: Identifier
    name: str
    status: RunStatus
    sim_time_ms: NonNegativeInt
    last_seq: NonNegativeInt
    schema_version: PositiveInt = 1
    map_id: str | None = None
    simulation_mode: Literal["rule", "hybrid"] = "rule"
    agent_count: NonNegativeInt = 0
    model_requests_used: NonNegativeInt = 0
    max_model_requests: NonNegativeInt = 0
    created_at: UtcTimestamp | None = None
    updated_at: UtcTimestamp | None = None


class RunList(ContractModel):
    items: tuple[RunSummary, ...]
    total: NonNegativeInt = 0


class DeleteRunResult(ContractModel):
    deleted: Literal[True] = True
    run_id: Identifier


class LocationNoteView(ContractModel):
    note_id: Identifier
    author_agent_id: Identifier
    text: str
    sim_time_ms: NonNegativeInt


class LocationView(ContractModel):
    location_id: Identifier
    name: str
    is_open: bool
    position: PositionConfig | None
    sector_id: str | None = None
    arena_id: str | None = None
    object_name: str | None = None
    notes: tuple[LocationNoteView, ...] = ()


class LastDecisionView(ContractModel):
    source: Literal["rule", "model", "human"]
    action: Literal["MOVE", "TALK", "WAIT", "JOIN_ACTIVITY", "PICK_UP", "PLACE"]
    target: Identifier | None
    summary: str
    memory_refs: tuple[Identifier, ...]
    emoji: str | None = None
    activity_description: str | None = None
    message: str | None = None


def committed_status(plan: dict, *, campus: bool) -> DecisionStatus:
    """Historical views can reproduce the committed decision, never live worker state."""
    last = plan.get("last_decision") if campus else None
    if not last:
        return DecisionStatus()
    return DecisionStatus(source=last.get("source", "rule"), summary=last.get("summary"))


class ActivityView(ActivityConfig):
    status: str = "scheduled"
    first_started_at_ms: NonNegativeInt | None = None
    active_host_agent_id: Identifier | None = None
    listener_agent_ids: tuple[Identifier, ...] = ()
    participant_count: NonNegativeInt = 0
    speech_count: NonNegativeInt = 0


class AgentView(ContractModel):
    activity_id: Identifier | None = None
    activity_role: Literal["host", "participant"] | None = None
    activity_kind: str | None = None
    is_sleeping: bool = False
    expected_wake_at_sim_time_ms: NonNegativeInt | None = None
    agent_id: Identifier
    name: str
    location_id: str | None
    location_name: str | None
    position: PositionConfig | None
    current_goal: Identifier | None
    action: CurrentMoveAction | None
    plan_version: NonNegativeInt
    last_decision: LastDecisionView | None
    decision_status: DecisionStatus = Field(default_factory=DecisionStatus)
    sprite_key: str = "default"
    tier: Literal["core", "background", "player"] = "core"
    arena_id: str | None = None
    emoji: str | None = None
    activity_description: str | None = None
    chatting_with: str | None = None


class RunBudgetView(ContractModel):
    used: NonNegativeInt
    reserved: NonNegativeInt
    max: NonNegativeInt


class ModelCallMetricsView(ContractModel):
    total: NonNegativeInt = 0
    succeeded: NonNegativeInt = 0
    failed: NonNegativeInt = 0
    timed_out: NonNegativeInt = 0
    cancelled: NonNegativeInt = 0
    running: NonNegativeInt = 0
    invalid_output: NonNegativeInt = 0
    avg_latency_ms: float | None = None
    p95_latency_ms: float | None = None
    total_input_tokens: NonNegativeInt = 0
    total_output_tokens: NonNegativeInt = 0


class DecisionMetricsView(ContractModel):
    model_decisions: NonNegativeInt = 0
    rule_decisions: NonNegativeInt = 0
    rule_fallbacks: NonNegativeInt = 0
    pending_jobs: NonNegativeInt = 0
    running_jobs: NonNegativeInt = 0
    completed_jobs: NonNegativeInt = 0
    failed_jobs: NonNegativeInt = 0
    cancelled_jobs: NonNegativeInt = 0
    rejected_proposals: NonNegativeInt = 0


class StreamGroupMetricsView(ContractModel):
    name: str
    consumers: NonNegativeInt = 0
    pending: NonNegativeInt = 0
    lag: NonNegativeInt | None = None


class RunMetricsView(ContractModel):
    run_id: Identifier
    status: RunStatus
    sim_time_ms: NonNegativeInt
    last_seq: NonNegativeInt
    sampled_at: UtcTimestamp = Field(default_factory=lambda: datetime.now(timezone.utc))
    simulation_mode: Literal["rule", "hybrid"] = "rule"
    agent_count: NonNegativeInt = 0
    core_agent_count: NonNegativeInt = 0
    background_agent_count: NonNegativeInt = 0
    moving_agents: NonNegativeInt = 0
    active_conversations: NonNegativeInt = 0
    budget: RunBudgetView
    model_calls: ModelCallMetricsView = Field(default_factory=ModelCallMetricsView)
    decisions: DecisionMetricsView = Field(default_factory=DecisionMetricsView)
    outbox_unpublished: NonNegativeInt = 0
    streams: tuple[StreamGroupMetricsView, ...] = ()
    redis_available: bool = True


class PlayerView(ContractModel):
    agent_id: Identifier
    nearby: tuple[Identifier, ...]
    pickup: tuple[Identifier, ...]
    conversation_id: Identifier | None = None
    last_speaker_id: Identifier | None = None
    locked_until_ms: NonNegativeInt | None = None
    speaking: bool = False
    ended: bool = False
    busy: bool = False
    message_limit: PositiveInt = 160


class RunView(RunSummary):
    player: PlayerView | None = None
    object_settings: ObjectSettings | None = None
    world_objects: tuple[ObjectView, ...] = ()
    replay_schedules: dict[str, list[dict]] | None = None
    campus_clock: CampusClock | None = None
    campus_time: str | None = None
    locations: tuple[LocationView, ...]
    agents: tuple[AgentView, ...]
    run_epoch: NonNegativeInt = 0
    sim_speed: Literal[1] = 1
    sampled_at: UtcTimestamp = Field(default_factory=lambda: datetime.now(timezone.utc))
    recovery_reason: str | None = None
    routes: tuple[RouteConfig, ...] = ()
    activities: tuple[ActivityView, ...] = ()
    rule_status: RuleStatus = Field(default_factory=RuleStatus)
    budget: RunBudgetView | None = None


class AgentScheduleView(ContractModel):
    schedule_id: Identifier
    at_sim_time_ms: NonNegativeInt
    target_location_id: Identifier
    target_location_name: str | None = None
    description: str = ""
    priority: Literal["high", "normal", "low"] = "normal"
    source: Literal["initial", "plan", "adjusted"] = "initial"


class MemoryView(ContractModel):
    category: str | None = None
    memory_id: Identifier
    source_event_id: Identifier
    content: str
    sim_time_ms: NonNegativeInt
    importance: NonNegativeInt = 0


class AgentDetail(AgentView):
    memories: tuple[MemoryView, ...]
    schedule: tuple[AgentScheduleView, ...] = ()


class EventPage(ContractModel):
    items: tuple[DomainEvent, ...]
    next_seq: NonNegativeInt
    has_more: bool


class SnapshotCursorView(ContractModel):
    seq: NonNegativeInt
    sim_time_ms: NonNegativeInt


class ReplayMetaView(ContractModel):
    run_id: Identifier
    experiment_id: Identifier
    name: str
    status: RunStatus
    schema_version: PositiveInt = 1
    map_id: str | None = None
    simulation_mode: Literal["rule", "hybrid"] = "rule"
    duration_ms: NonNegativeInt
    total_seq: NonNegativeInt
    event_count: NonNegativeInt
    is_live_running: bool = False
    snapshot_cursors: tuple[SnapshotCursorView, ...] = ()
    initial_state: RunView


class ReplayStateView(ContractModel):
    run_id: Identifier
    seq: NonNegativeInt
    sim_time_ms: NonNegativeInt
    snapshot_seq_used: NonNegativeInt | None = None
    state: RunView


class WorkbenchQueries(Protocol):
    async def list_runs(
        self,
        *,
        status: RunStatus | None = None,
        simulation_mode: Literal["rule", "hybrid"] | None = None,
        map_id: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> RunList: ...
    async def state(self, run_id: str) -> RunView: ...
    async def events(self, run_id: str, after_seq: int, limit: int, *, activity_id: str | None = None, public_speech: bool = False, to_seq: int | None = None) -> EventPage: ...
    async def receipt(self, run_id: str, command_id: str) -> CommandReceipt: ...
    async def agent(self, run_id: str, agent_id: str) -> AgentDetail: ...
    async def metrics(self, run_id: str) -> RunMetricsView: ...


class DecisionSummaries(Protocol):
    async def run_summaries(self, run_id: str) -> tuple[RuleStatus, dict[str, DecisionStatus]]: ...
    async def agent_status(self, run_id: str, agent_id: str) -> DecisionStatus: ...
