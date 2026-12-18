"""Experiment use cases; persistence adapters own each atomic save. 规范位置：app.experiments.service。"""
from typing import Literal, Protocol

from app.experiments.configuration import default_config, default_v3_config
from app.kernel.contract_types import ContractModel, FrozenJsonObject, Identifier, UtcTimestamp


class TemplateView(ContractModel):
    template_id: str = "campus-w2"
    name: str
    config: FrozenJsonObject


class ExperimentSummary(ContractModel):
    experiment_id: Identifier
    name: str
    updated_at: UtcTimestamp


class ExperimentView(ExperimentSummary):
    config: FrozenJsonObject


class ExperimentList(ContractModel):
    items: tuple[ExperimentSummary, ...]


class CreateExperimentResult(ContractModel):
    created: bool
    experiment: ExperimentView


class ExperimentStore(Protocol):
    async def list(self) -> ExperimentList: ...
    async def get(self, experiment_id: str) -> ExperimentView: ...
    async def create(self, experiment_id: str, name: str, config: dict) -> CreateExperimentResult: ...
    async def replace(self, experiment_id: str, name: str, config: dict) -> ExperimentView: ...


class ExperimentService:
    def __init__(self, store: ExperimentStore):
        self.store = store

    def default_template(self) -> TemplateView:
        config = default_config()
        return TemplateView(name=config["name"], config=config)

    def v3_template(self, preset: Literal["demo8", "demo8_hybrid", "town25"] = "demo8") -> TemplateView:
        config = default_v3_config(preset=preset)
        return TemplateView(template_id="campus-v3", name=config["name"], config=config)

    async def list(self) -> ExperimentList:
        return await self.store.list()

    async def get(self, experiment_id: str) -> ExperimentView:
        return await self.store.get(experiment_id)

    async def create(self, experiment_id: str, name: str, config: dict) -> CreateExperimentResult:
        return await self.store.create(experiment_id, name, config)

    async def replace(self, experiment_id: str, name: str, config: dict) -> ExperimentView:
        return await self.store.replace(experiment_id, name, config)
