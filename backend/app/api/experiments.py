"""HTTP endpoints for the W2 template, experiments and run creation."""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import Field

from app.application.experiments import ExperimentList, ExperimentService, ExperimentView, TemplateView
from app.application.runs import RunCreationService, check_request_limit
from app.application.workbench import RunSummary
from app.domain.configuration import V3PresetName
from app.domain.contract_types import ContractModel, FrozenJsonObject, Identifier
from app.infrastructure.postgres.factories import build_experiment_service, build_run_creation_service

router = APIRouter(tags=["experiments"])
RecordID = Annotated[Identifier, Field(max_length=128)]
ExperimentID = Annotated[str, Path(min_length=1, max_length=128)]


class ExperimentInput(ContractModel):
    name: Annotated[Identifier, Field(max_length=200)]
    config: FrozenJsonObject


class ExperimentCreation(ExperimentInput):
    experiment_id: RecordID


class BindingIntent(ContractModel):
    preset: str
    version: str


class RunCreation(ContractModel):
    personal: BindingIntent | None = None
    run_id: RecordID
    experiment_id: RecordID


def experiments(request: Request) -> ExperimentService:
    return build_experiment_service(request.app.state.resources)


def runs(request: Request) -> RunCreationService:
    return build_run_creation_service(request.app.state.resources)


Experiments = Annotated[ExperimentService, Depends(experiments)]
Runs = Annotated[RunCreationService, Depends(runs)]


@router.get("/templates/campus-w2", response_model=TemplateView)
async def default_template(service: Experiments) -> TemplateView:
    return service.default_template()


@router.get("/templates/campus-v3", response_model=TemplateView)
async def v3_template(
    service: Experiments,
    preset: Annotated[V3PresetName, Query()] = "demo8",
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
async def create_experiment(body: ExperimentCreation, request: Request, response: Response, service: Experiments) -> ExperimentView:
    config = body.config.to_dict()
    check_request_limit(config, getattr(request.state, "teacher_limit", None))
    result = await service.create(body.experiment_id, body.name, config)
    response.status_code = 201 if result.created else 200
    return result.experiment


@router.put("/experiments/{experiment_id}", response_model=ExperimentView)
async def replace_experiment(experiment_id: ExperimentID, body: ExperimentInput, service: Experiments) -> ExperimentView:
    return await service.replace(experiment_id, body.name, body.config.to_dict())


@router.post("/runs", response_model=RunSummary, status_code=201,
             responses={200: {"model": RunSummary}})
async def create_run(body: RunCreation, request: Request, response: Response, service: Runs) -> RunSummary:
    limit = getattr(request.state, "teacher_limit", None)
    if limit is not None:
        if body.personal:
            raise HTTPException(403, "助教账号不能绑定个人模型。")
        result = await service.create(body.run_id, body.experiment_id, request_limit=limit)
    elif body.personal:
        vault = request.app.state.vault
        owner = vault.owner(request)
        cred = vault.credential(owner, body.personal.preset, body.personal.version)
        result = await service.create(body.run_id, body.experiment_id, access=cred.metadata(owner))
        if vault.sessions.get(owner) is cred and result.run.status in ("DRAFT", "READY"):
            vault.bindings.setdefault(body.run_id, (owner, cred))
    else:
        result = await service.create(body.run_id, body.experiment_id)
    response.status_code = 201 if result.created else 200
    return RunSummary.model_validate(result.run.model_dump())
