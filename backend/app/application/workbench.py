"""Read DTOs and query port for the W1 workbench; no storage dependency."""
from datetime import datetime, timezone
from typing import Annotated, Literal, Protocol

from pydantic import Field

from app.domain.commands import CommandReceipt
from app.domain.contract_types import ContractModel, FrozenJsonObject, Identifier, NonNegativeInt, PositiveInt, UtcTimestamp
from app.domain.events import DomainEvent
from app.domain.run_states import RunStatus


class RunSummary(ContractModel):
    run_id: Identifier
    name: str
    status: RunStatus
    sim_time_ms: NonNegativeInt
    last_seq: NonNegativeInt
    experiment_id: Identifier | None = None


class Position(ContractModel):
    x: Annotated[float, Field(allow_inf_nan=False)]
    y: Annotated[float, Field(allow_inf_nan=False)]


class MoveSegment(ContractModel):
    route_id: Identifier
    path: Annotated[tuple[Position, ...], Field(min_length=2)]
    duration_ms: PositiveInt


class RouteView(MoveSegment):
    from_location_id: Identifier
    to_location_id: Identifier
    bidirectional: bool


class MoveView(ContractModel):
    action_id: Identifier
    type: Literal["MOVE"] = "MOVE"
    from_location_id: Identifier
    to_location_id: Identifier
    segments: Annotated[tuple[MoveSegment, ...], Field(min_length=1)]
    started_at_ms: NonNegativeInt
    ends_at_ms: NonNegativeInt


class DecisionStatus(ContractModel):
    status: Literal["idle", "pending", "running", "failed"] = "idle"
    source: Literal["rule"] = "rule"
    summary: str | None = None
    error_code: str | None = None


class RuleStatus(ContractModel):
    mode: Literal["rule"] = "rule"
    status: Literal["ok", "degraded"]
    failed_jobs: NonNegativeInt = 0
    message: str | None = None


class DecisionReads(Protocol):
    async def agent_status(self, run_id: str, agent_id: str) -> DecisionStatus: ...
    async def run_status(self, run_id: str) -> RuleStatus: ...


class LocationView(ContractModel):
    location_id: Identifier
    name: str
    is_open: bool
    position: Position | None = None


class AgentView(ContractModel):
    agent_id: Identifier
    name: str
    location_id: str | None
    location_name: str | None
    position: Position | None = None
    current_goal: str | None = None
    action: MoveView | None = None
    plan_version: NonNegativeInt = 0
    last_decision: FrozenJsonObject | None = None
    decision_status: DecisionStatus | None = None


class RunView(RunSummary):
    locations: tuple[LocationView, ...]
    agents: tuple[AgentView, ...]
    run_epoch: NonNegativeInt = 0
    sim_speed: Literal[1] = 1
    sampled_at: UtcTimestamp = Field(default_factory=lambda: datetime.now(timezone.utc))
    recovery_reason: str | None = None
    routes: tuple[RouteView, ...] = ()
    rule_status: RuleStatus | None = None


class MemoryView(ContractModel):
    memory_id: Identifier
    source_event_id: Identifier
    content: str
    sim_time_ms: NonNegativeInt


class AgentDetail(AgentView):
    memories: tuple[MemoryView, ...]


class EventPage(ContractModel):
    items: tuple[DomainEvent, ...]
    next_seq: NonNegativeInt
    has_more: bool


class WorkbenchQueries(Protocol):
    async def list_runs(self) -> tuple[RunSummary, ...]: ...
    async def state(self, run_id: str) -> RunView: ...
    async def events(self, run_id: str, after_seq: int, limit: int) -> EventPage: ...
    async def receipt(self, run_id: str, command_id: str) -> CommandReceipt: ...
    async def agent(self, run_id: str, agent_id: str) -> AgentDetail: ...
