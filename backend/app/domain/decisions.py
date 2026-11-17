"""Validated strategy input/output; no perception or decision algorithms.

W2 contract section 6 expands DecisionContext with the rule-loop fields while
keeping every original field's meaning. Old callers (W1 notice slice) may omit
the new fields; the W2 Worker must fill them completely.
"""
from enum import StrEnum
from typing import Literal

from pydantic import StrictBool, StrictFloat, StrictInt, StrictStr

from app.domain.contract_types import ContractModel, Identifier, NonNegativeInt, PositiveInt


class ActionType(StrEnum):
    MOVE = "MOVE"
    TALK = "TALK"
    WAIT = "WAIT"
    JOIN_ACTIVITY = "JOIN_ACTIVITY"


class Position(ContractModel):
    x: StrictInt | StrictFloat
    y: StrictInt | StrictFloat


class ScheduleItem(ContractModel):
    """Contract section 2 schedule_item: times are sim-ms, ordered by time then id."""

    schedule_id: Identifier
    at_sim_time_ms: NonNegativeInt
    target_location_id: Identifier


class ActionSegment(ContractModel):
    route_id: Identifier
    path: tuple[Position, ...]
    duration_ms: NonNegativeInt


class CurrentAction(ContractModel):
    """Contract section 8 action shape; only MOVE exists in W2."""

    action_id: Identifier
    type: Literal["MOVE"]
    from_location_id: Identifier
    to_location_id: Identifier
    segments: tuple[ActionSegment, ...]
    started_at_ms: NonNegativeInt
    ends_at_ms: NonNegativeInt


class KnownLocation(ContractModel):
    location_id: Identifier
    name: StrictStr
    position: Position


class PendingStimulus(ContractModel):
    """Merged stimulus kept on an unfinished job; becomes the next task's source."""

    event_id: Identifier
    event_seq: PositiveInt
    correlation_id: Identifier


class DecisionContext(ContractModel):
    run_id: Identifier
    agent_id: Identifier
    run_epoch: NonNegativeInt
    agent_plan_version: NonNegativeInt
    visible_facts: tuple[StrictStr, ...]
    model_allowed: StrictBool
    # W2 additions; defaults keep the W1 slice callers compatible.
    sim_time_ms: NonNegativeInt = 0
    context_event_seq: NonNegativeInt = 0
    location_id: Identifier | None = None
    current_action: CurrentAction | None = None
    schedule: tuple[ScheduleItem, ...] = ()
    completed_schedule_ids: tuple[Identifier, ...] = ()
    known_locations: tuple[KnownLocation, ...] = ()
    resource_revisions: tuple[tuple[Identifier, NonNegativeInt], ...] = ()


class ActionProposal(ContractModel):
    agent_id: Identifier
    action: ActionType
    target: Identifier | None
    source: Literal["model", "rule"]
    summary: StrictStr
    memory_refs: tuple[Identifier, ...] = ()


class JobResult(ContractModel):
    """Persisted decision_jobs.result; proposal and its command commit together."""

    proposal: ActionProposal
    proposal_command_id: Identifier | None = None
    next_evaluation_at_sim_time_ms: NonNegativeInt | None = None
    error_code: StrictStr | None = None


class DecisionStatusView(ContractModel):
    """Contract section 8 decision_status, from the DecisionReadService."""

    status: Literal["idle", "pending", "running", "failed"]
    source: Literal["model", "rule"] = "rule"
    summary: StrictStr | None = None
    error_code: StrictStr | None = None
    job_status: Literal["pending", "running", "completed", "failed", "cancelled"] | None = None


class RuleStatusView(ContractModel):
    """Contract section 8 rule_status, from the DecisionReadService."""

    mode: Literal["rule"] = "rule"
    status: Literal["ok", "degraded"]
    failed_jobs: NonNegativeInt
    message: StrictStr | None = None
