"""Run creation boundary; no editable configuration is read at StartRun."""
from typing import Literal, Protocol

from app.domain.contract_types import (
    ContractModel, Identifier, NonNegativeInt, PositiveInt, UtcTimestamp,
)
from app.domain.run_states import RunStatus


class CreationRunSummary(ContractModel):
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


class CreateRunResult(ContractModel):
    created: bool
    run: CreationRunSummary


class RunCreationStore(Protocol):
    async def create(self, run_id: str, experiment_id: str, *, access: dict | None = None) -> CreateRunResult: ...


class RunCreationService:
    def __init__(self, store: RunCreationStore):
        self.store = store

    async def create(self, run_id: str, experiment_id: str, *, access: dict | None = None) -> CreateRunResult:
        return await self.store.create(run_id, experiment_id, **({"access": access} if access else {}))
