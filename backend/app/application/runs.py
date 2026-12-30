"""Run creation boundary; no editable configuration is read at StartRun."""
from typing import Literal, Protocol

from app.domain.contract_types import (
    ContractModel, Identifier, NonNegativeInt, PositiveInt, UtcTimestamp,
)
from app.domain.run_states import RunStatus


class RequestLimitExceeded(Exception):
    pass


def check_request_limit(config: dict, limit: int | None) -> None:
    if limit is None:
        return
    if config.get("model_access"):
        raise RequestLimitExceeded("助教账号不能绑定个人模型。")
    if config.get("simulation_mode", "rule") == "rule":
        return
    budget = config.get("budget")
    count = budget.get("max_model_requests", 2000) if isinstance(budget, dict) else 2000
    if not limit or type(count) is not int or count > limit:
        raise RequestLimitExceeded(f"助教每局最多可请求模型 {limit} 次。请使用纯规则模式或在限额内新建实验。")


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
    async def create(self, run_id: str, experiment_id: str, *, access: dict | None = None,
                     request_limit: int | None = None) -> CreateRunResult: ...


class RunCreationService:
    def __init__(self, store: RunCreationStore):
        self.store = store

    async def create(self, run_id: str, experiment_id: str, *, access: dict | None = None,
                     request_limit: int | None = None) -> CreateRunResult:
        if request_limit is not None:
            return await self.store.create(run_id, experiment_id, request_limit=request_limit)
        return await self.store.create(run_id, experiment_id, **({"access": access} if access else {}))
