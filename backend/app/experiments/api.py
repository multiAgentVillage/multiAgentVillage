"""HTTP endpoints for the W2/v3 templates and experiments. 规范位置：app.experiments.api。"""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import Field

from app.experiments.service import ExperimentList, ExperimentService, ExperimentView, TemplateView
from app.kernel.contract_types import ContractModel, FrozenJsonObject, Identifier

router = APIRouter(tags=["experiments"])
RecordID = Annotated[Identifier, Field(max_length=128)]
ExperimentID = Annotated[str, Path(min_length=1, max_length=128)]


class ExperimentInput(ContractModel):
    name: Annotated[Identifier, Field(max_length=200)]
    config: FrozenJsonObject


class ExperimentCreation(ExperimentInput):
    experiment_id: RecordID


def experiments(request: Request) -> ExperimentService:
    return request.app.state.experiments


Experiments = Annotated[ExperimentService, Depends(experiments)]


@router.get("/templates/campus-w2", response_model=TemplateView)
async def default_template(service: Experiments) -> TemplateView:
    return service.default_template()


@router.get("/templates/campus-v3", response_model=TemplateView)
async def v3_template(
    service: Experiments,
    preset: Annotated[Literal["demo8", "demo8_hybrid", "town25"], Query()] = "demo8",
) -> TemplateView:
    return service.v3_template(preset=preset)


@router.get("/experiments", response_model=ExperimentList)
async def list_experiments(service: Experiments) -> ExperimentList:
    return await service.list()


@router.get("/experiments/{experiment_id}", response_model=ExperimentView)
async def get_experiment(experiment_id: ExperimentID, service: Experiments) -> ExperimentView:
    return await service.get(experiment_id)


@router.post("/experiments", response_model=ExperimentView, status_code=201,
             responses={200: {"model": ExperimentView}})
async def create_experiment(body: ExperimentCreation, response: Response, service: Experiments) -> ExperimentView:
    result = await service.create(body.experiment_id, body.name, body.config.to_dict())
    response.status_code = 201 if result.created else 200
    return result.experiment


@router.put("/experiments/{experiment_id}", response_model=ExperimentView)
async def replace_experiment(experiment_id: ExperimentID, body: ExperimentInput, service: Experiments) -> ExperimentView:
    return await service.replace(experiment_id, body.name, body.config.to_dict())
