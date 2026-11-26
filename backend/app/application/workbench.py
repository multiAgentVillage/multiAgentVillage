"""Read DTOs and query port for the workbench."""
from datetime import datetime, timezone
from typing import Literal, Protocol

from pydantic import Field

from app.application.decision_service import DecisionStatus, RuleStatus
from app.domain.commands import CommandReceipt
from app.domain.configuration import ActivityConfig, PositionConfig, RouteConfig
from app.domain.contract_types import ContractModel, Identifier, NonNegativeInt, UtcTimestamp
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


class LocationView(ContractModel):
    location_id: Identifier
    name: str
    is_open: bool
    position: PositionConfig | None


class LastDecisionView(ContractModel):
    source: Literal["rule"]
    action: Literal["MOVE", "WAIT"]
    target: Identifier | None
    summary: str
    memory_refs: tuple[Identifier, ...]


class AgentView(ContractModel):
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


class RunView(RunSummary):
    locations: tuple[LocationView, ...]
    agents: tuple[AgentView, ...]
    run_epoch: NonNegativeInt = 0
    sim_speed: Literal[1] = 1
    sampled_at: UtcTimestamp = Field(default_factory=lambda: datetime.now(timezone.utc))
    recovery_reason: str | None = None
    routes: tuple[RouteConfig, ...] = ()
    activities: tuple[ActivityConfig, ...] = ()
    rule_status: RuleStatus = Field(default_factory=RuleStatus)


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


class DecisionSummaries(Protocol):
    async def run_summaries(self, run_id: str) -> tuple[RuleStatus, dict[str, DecisionStatus]]: ...
    async def agent_status(self, run_id: str, agent_id: str) -> DecisionStatus: ...
