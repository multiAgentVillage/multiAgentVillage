"""Run creation boundary; no editable configuration is read at StartRun."""
from typing import Protocol

from app.domain.contract_types import ContractModel, Identifier, NonNegativeInt
from app.domain.run_states import RunStatus


class CreationRunSummary(ContractModel):
    run_id: Identifier
    experiment_id: Identifier
    name: str
    status: RunStatus
    sim_time_ms: NonNegativeInt
    last_seq: NonNegativeInt


class CreateRunResult(ContractModel):
    created: bool
    run: CreationRunSummary


class RunCreationStore(Protocol):
    async def create(self, run_id: str, experiment_id: str) -> CreateRunResult: ...


class RunCreationService:
    def __init__(self, store: RunCreationStore):
        self.store = store

    async def create(self, run_id: str, experiment_id: str) -> CreateRunResult:
        return await self.store.create(run_id, experiment_id)
