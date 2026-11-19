"""C's transport ports; A owns validation, normalized IDs and all transactions."""
from typing import Annotated, Literal, Protocol, TypedDict

from pydantic import Field

from app.application.workbench import RunSummary
from app.domain.contract_types import ContractModel, FrozenJsonObject, Identifier, UtcTimestamp

WireID = Annotated[Identifier, Field(max_length=128)]
Name = Annotated[str, Field(strict=True, min_length=1, max_length=200)]


class TemplateView(ContractModel):
    template_id: Literal["campus-w2"] = "campus-w2"
    name: Name
    config: FrozenJsonObject


class ExperimentSummary(ContractModel):
    experiment_id: WireID
    name: Name
    updated_at: UtcTimestamp


class ExperimentView(ExperimentSummary):
    # Keep schema=1 readable; A validates editable schema=2 semantically.
    config: FrozenJsonObject


class CreateExperiment(ContractModel):
    experiment_id: WireID
    name: Name
    config: FrozenJsonObject


class ReplaceExperiment(ContractModel):
    name: Name
    config: FrozenJsonObject


class CreateRun(ContractModel):
    run_id: WireID
    experiment_id: WireID


class ExperimentCreation(TypedDict):
    created: bool
    experiment: ExperimentView


class RunCreation(TypedDict):
    created: bool
    run: RunSummary


class ConfigurationInvalid(ValueError):
    """Adapter error for A's field errors, with paths relative to the request body."""
    def __init__(self, errors: list[dict]) -> None:
        self.errors = errors
        super().__init__("configuration invalid")


class ExperimentService(Protocol):
    async def default_template(self) -> TemplateView: ...
    async def list(self) -> tuple[ExperimentSummary, ...]: ...
    async def get(self, experiment_id: str) -> ExperimentView: ...
    async def create(self, experiment_id: str, name: str, config: FrozenJsonObject) -> ExperimentCreation: ...
    async def replace(self, experiment_id: str, name: str, config: FrozenJsonObject) -> ExperimentView: ...


class RunCreationService(Protocol):
    async def create(self, run_id: str, experiment_id: str) -> RunCreation: ...
