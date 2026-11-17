"""B-owned ports for the rule job loop.

These mirror the contract section 7 entry points that A provides
(RuleContextReader, PostgresTransactionalCommandWriter) so the W2 worker can be
built and tested with doubles before A's PostgreSQL implementations land.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from app.domain.commands import CommandEnvelope, CommandReceipt
from app.domain.decisions import DecisionContext, DecisionStatusView, RuleStatusView
from app.domain.events import DomainEvent


class StaleClaimError(RuntimeError):
    """A completed/retried claim tried to write its result after losing the lease."""


@dataclass(frozen=True)
class ClaimedJob:
    job_id: str
    task_key: str
    run_id: str
    agent_id: str
    source_event_id: str
    source_correlation_id: str
    run_epoch: int
    agent_plan_version: int
    context_event_seq: int
    input_context: dict[str, Any]
    needs_reevaluation: bool
    attempts: int
    claim_token: str


@dataclass(frozen=True)
class ObservationEffects:
    claimed: bool
    created: int = 0
    merged: int = 0
    cancelled: int = 0


@dataclass(frozen=True)
class WakeTarget:
    run_id: str
    run_epoch: int
    agent_id: str
    agent_plan_version: int
    due_sim_time_ms: int
    source_event_id: str
    source_event_seq: int


@dataclass(frozen=True)
class RetryOutcome:
    allowed: bool
    reason: str | None = None
    job_id: str | None = None


class RuleContextReader(Protocol):
    """A provides the PostgreSQL implementation; contract section 6 context."""

    async def load(self, run_id: str, agent_id: str) -> DecisionContext: ...


class TransactionalCommandWriter(Protocol):
    """A's transaction-scoped command port; never commits by itself."""

    def __init__(self, session: object) -> None: ...

    async def append(
        self, envelope: CommandEnvelope, correlation_id: str, causation_id: str,
    ) -> CommandReceipt: ...


class RuleObservationStore(Protocol):
    """Receipt + task creation/merge/cancel in one committed transaction."""

    async def observe(self, event: DomainEvent) -> ObservationEffects: ...


class DecisionJobStore(Protocol):
    async def claim(self, limit: int, *, lease_seconds: float, now: datetime) -> tuple[ClaimedJob, ...]: ...
    async def lock(self, job_id: str, claim_token: str, attempts: int, *, session: object) -> None: ...
    async def complete(
        self, job_id: str, claim_token: str, attempts: int, result: dict[str, Any], *, session: object,
    ) -> None: ...
    async def retry(
        self, job_id: str, claim_token: str, attempts: int, *, delay_seconds: float,
        error_code: str | None,
    ) -> None: ...
    async def fail(self, job_id: str, claim_token: str, attempts: int, error_code: str) -> None: ...
    async def create_wake(self, target: WakeTarget, task_key: str, *, now: datetime) -> bool: ...
    async def reset_failed(self, job_id: str) -> RetryOutcome: ...


class WakeStore(Protocol):
    """Read A's saved plan wake points; only RUNNING schema=2 runs qualify."""

    async def query_due(self, *, limit: int) -> tuple[WakeTarget, ...]: ...


class DecisionReadQueries(Protocol):
    async def agent_status(self, run_id: str, agent_id: str) -> DecisionStatusView: ...
    async def run_status(self, run_id: str) -> RuleStatusView: ...
