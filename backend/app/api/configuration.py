"""Forward to A's services; no ORM imports or world writes in HTTP handlers."""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response

from app.application.configuration import (
    ConfigurationInvalid, CreateExperiment, CreateRun, ExperimentService,
    ExperimentSummary, ExperimentView, ReplaceExperiment, RunCreationService, TemplateView,
)
from app.application.workbench import RunSummary
from app.domain.contract_types import ContractModel

router = APIRouter(tags=["configuration"])
ExperimentID = Annotated[str, Path(min_length=1, max_length=128)]


class ExperimentList(ContractModel):
    items: tuple[ExperimentSummary, ...]


def experiment_service(request: Request) -> ExperimentService:
    service = getattr(request.app.state, "experiment_service", None)
    if service is None:
        raise HTTPException(503, "W2实验服务尚未装配，请保留原请求后重试")
    return service


def run_creation_service(request: Request) -> RunCreationService:
    service = getattr(request.app.state, "run_creation_service", None)
    if service is None:
        raise HTTPException(503, "W2新建运行服务尚未装配，请保留原请求后重试")
    return service


async def validated(awaitable):
    try:
        return await awaitable
    except ConfigurationInvalid as exc:
        raise HTTPException(422, detail=[{
            **error, "loc": ["body", *error.get("loc", [])],
            "type": error.get("type", "value_error"),
        } for error in exc.errors]) from exc


@router.get("/templates/campus-w2", response_model=TemplateView)
async def template(service: Annotated[ExperimentService, Depends(experiment_service)]):
    return await service.default_template()


@router.get("/experiments", response_model=ExperimentList)
async def list_experiments(service: Annotated[ExperimentService, Depends(experiment_service)]):
    return ExperimentList(items=await service.list())


@router.get("/experiments/{experiment_id}", response_model=ExperimentView)
async def get_experiment(experiment_id: ExperimentID, service: Annotated[ExperimentService, Depends(experiment_service)]):
    return await service.get(experiment_id)


@router.post("/experiments", response_model=ExperimentView, status_code=201)
async def create_experiment(body: CreateExperiment, response: Response,
                            service: Annotated[ExperimentService, Depends(experiment_service)]):
    result = await validated(service.create(body.experiment_id, body.name, body.config))
    response.status_code = 201 if result["created"] else 200
    return result["experiment"]


@router.put("/experiments/{experiment_id}", response_model=ExperimentView)
async def replace_experiment(experiment_id: ExperimentID, body: ReplaceExperiment,
                             service: Annotated[ExperimentService, Depends(experiment_service)]):
    return await validated(service.replace(experiment_id, body.name, body.config))


@router.post("/runs", response_model=RunSummary, status_code=201)
async def create_run(body: CreateRun, response: Response,
                     service: Annotated[RunCreationService, Depends(run_creation_service)]):
    result = await validated(service.create(body.run_id, body.experiment_id))
    response.status_code = 201 if result["created"] else 200
    return result["run"]
