"""HTTP endpoints for run creation. 规范位置：app.simulation.api。"""
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field

from app.simulation.runs import CreationRunSummary, RunCreationService
from app.kernel.contract_types import ContractModel, Identifier

router = APIRouter(tags=["runs"])
RecordID = Annotated[Identifier, Field(max_length=128)]


class RunCreation(ContractModel):
    run_id: RecordID
    experiment_id: RecordID


def runs(request: Request) -> RunCreationService:
    return request.app.state.run_creation


Runs = Annotated[RunCreationService, Depends(runs)]


@router.post("/runs", response_model=CreationRunSummary, status_code=201,
             responses={200: {"model": CreationRunSummary}})
async def create_run(body: RunCreation, response: Response, service: Runs) -> CreationRunSummary:
    result = await service.create(body.run_id, body.experiment_id)
    response.status_code = 201 if result.created else 200
    return result.run
