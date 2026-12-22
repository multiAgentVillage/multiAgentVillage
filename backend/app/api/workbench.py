"""HTTP/WS transport only: Facade writes, read/replay services query, no ORM here."""
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import Field, ValidationInfo, field_validator

from app.application.player import PlayerRequest
from app.application.replay_service import ReplayService
from app.api.model_session import guard
from app.application.simulation_facade import SimulationFacade
from app.application.workbench import (
    AgentDetail,
    DeleteRunResult,
    EventPage,
    ReplayMetaView,
    ReplayStateView,
    RunList,
    RunMetricsView,
    RunView,
    WorkbenchQueries,
)
from app.domain.commands import CommandEnvelope, CommandKind, CommandReceipt
from app.domain.contract_types import ContractModel, FrozenJsonObject, Identifier, PositiveInt
from app.domain.run_states import RunStatus
from app.ports.repositories import RunArchiveStore

router = APIRouter(tags=["workbench"])
RunID = Annotated[str, Path(min_length=1, max_length=128)]
AgentID = Annotated[str, Path(min_length=1, max_length=128)]
PUBLIC_COMMANDS = frozenset({
    CommandKind.VALIDATE_CONFIG, CommandKind.START, CommandKind.PAUSE,
    CommandKind.RESUME, CommandKind.STOP, CommandKind.PUBLISH_NOTICE,
    CommandKind.PLACE_OBJECT, CommandKind.REMOVE_OBJECT,
})


class CommandSubmission(ContractModel):
    request_id: Annotated[Identifier, Field(max_length=128)]
    type: CommandKind
    schema_version: PositiveInt = 1
    payload: FrozenJsonObject

    @field_validator("type")
    @classmethod
    def public_type(cls, value: CommandKind) -> CommandKind:
        if value not in PUBLIC_COMMANDS:
            raise ValueError("该命令不能通过工作台提交")
        return value

    @field_validator("schema_version")
    @classmethod
    def current_version(cls, value: int) -> int:
        if value != 1:
            raise ValueError("仅支持 schema_version=1")
        return value

    @field_validator("payload")
    @classmethod
    def known_fields(cls, value: FrozenJsonObject, info: ValidationInfo) -> FrozenJsonObject:
        kind = info.data.get("type")
        if kind is CommandKind.PUBLISH_NOTICE:
            allowed = {"content", "recipient_agent_ids"}
        elif kind is CommandKind.PLACE_OBJECT:
            allowed = {"name", "description", "portable", "tile_x", "tile_y", "visibility"}
        elif kind is CommandKind.REMOVE_OBJECT:
            allowed = {"object_id", "version"}
        elif kind in PUBLIC_COMMANDS:
            allowed = set()
        else:
            return value
        if value.keys() - allowed:
            raise ValueError("payload 包含此命令不支持的字段")
        return value


async def facade(request: Request, run_id: RunID) -> SimulationFacade:
    if request.method == "POST":
        data = await request.json()
        await guard(request, run_id, isinstance(data, dict) and data.get("type") in ("StartRun", "ResumeRun"))
    from app.bootstrap import build_facade
    return build_facade(request.app.state.resources)


def queries(request: Request) -> WorkbenchQueries:
    from app.bootstrap import build_queries
    return build_queries(request.app.state.resources)


def replay_service(request: Request) -> ReplayService:
    from app.bootstrap import build_replay_service
    return build_replay_service(request.app.state.resources)


def archive_service(request: Request) -> RunArchiveStore:
    from app.bootstrap import build_archive_service
    return build_archive_service(request.app.state.resources)


@router.get("/runs", response_model=RunList)
async def list_runs(
    reads: Annotated[WorkbenchQueries, Depends(queries)],
    status: Annotated[RunStatus | None, Query()] = None,
    simulation_mode: Annotated[Literal["rule", "hybrid"] | None, Query()] = None,
    map_id: Annotated[str | None, Query(max_length=128)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RunList:
    return await reads.list_runs(
        status=status,
        simulation_mode=simulation_mode,
        map_id=map_id,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.delete("/runs/{run_id}", response_model=DeleteRunResult)
async def delete_run(
    run_id: RunID,
    request: Request,
    archive: Annotated[RunArchiveStore, Depends(archive_service)],
) -> DeleteRunResult:
    if hasattr(request.app.state, "vault"):
        await guard(request, run_id)
    deleted_id = await archive.delete_run(run_id)
    if hasattr(request.app.state, "vault"):
        request.app.state.vault.bindings.pop(run_id, None)
    connections = getattr(request.app.state, "connections", None)
    if connections is not None:
        await connections.close_run(deleted_id)
    return DeleteRunResult(deleted=True, run_id=deleted_id)


@router.get("/runs/{run_id}/state", response_model=RunView)
async def state(run_id: RunID, reads: Annotated[WorkbenchQueries, Depends(queries)]) -> RunView:
    return await reads.state(run_id)


@router.get("/runs/{run_id}/metrics", response_model=RunMetricsView)
async def metrics(run_id: RunID, reads: Annotated[WorkbenchQueries, Depends(queries)]) -> RunMetricsView:
    return await reads.metrics(run_id)


@router.post("/runs/{run_id}/player-actions", response_model=CommandReceipt, status_code=202)
async def player_action(
    run_id: RunID, body: PlayerRequest, service: Annotated[SimulationFacade, Depends(facade)],
    reads: Annotated[WorkbenchQueries, Depends(queries)],
) -> CommandReceipt:
    view = await reads.state(run_id)
    try:
        command = body.command(view)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return await service.submit(command)


@router.post("/runs/{run_id}/commands", response_model=CommandReceipt, status_code=202)
async def submit(
    run_id: RunID, body: CommandSubmission, service: Annotated[SimulationFacade, Depends(facade)],
    correlation_id: Annotated[str | None, Header(alias="X-Correlation-ID", min_length=1, max_length=128)] = None,
) -> CommandReceipt:
    envelope = CommandEnvelope(
        command_id=f"cmd-{uuid4().hex}", request_id=body.request_id,
        run_id=run_id, type=body.type, schema_version=body.schema_version, payload=body.payload,
    )
    if correlation_id is None:
        return await service.submit(envelope)
    return await service.submit(envelope, correlation_id=correlation_id)


@router.get("/runs/{run_id}/commands/{command_id}", response_model=CommandReceipt)
async def receipt(run_id: RunID, command_id: Annotated[str, Path(min_length=1, max_length=128)],
                  reads: Annotated[WorkbenchQueries, Depends(queries)]) -> CommandReceipt:
    return await reads.receipt(run_id, command_id)


@router.get("/runs/{run_id}/events", response_model=EventPage)
async def events(run_id: RunID, reads: Annotated[WorkbenchQueries, Depends(queries)],
                 after_seq: Annotated[int, Query(ge=0)] = 0,
                 limit: Annotated[int, Query(ge=1, le=200)] = 100,
                 activity_id: str | None = None, public_speech: bool = False,
                 to_seq: Annotated[int | None, Query(ge=0)] = None) -> EventPage:
    if activity_id or public_speech or to_seq is not None:
        return await reads.events(run_id, after_seq, limit, activity_id=activity_id,
                                  public_speech=public_speech, to_seq=to_seq)
    return await reads.events(run_id, after_seq, limit)


@router.get("/runs/{run_id}/agents/{agent_id}", response_model=AgentDetail)
async def agent(run_id: RunID, agent_id: AgentID,
                reads: Annotated[WorkbenchQueries, Depends(queries)]) -> AgentDetail:
    return await reads.agent(run_id, agent_id)


@router.get("/runs/{run_id}/replay/meta", response_model=ReplayMetaView)
async def replay_meta(
    run_id: RunID,
    replay: Annotated[ReplayService, Depends(replay_service)],
) -> ReplayMetaView:
    return await replay.bootstrap(run_id)


@router.get("/runs/{run_id}/replay/state", response_model=ReplayStateView)
async def replay_state(
    run_id: RunID,
    replay: Annotated[ReplayService, Depends(replay_service)],
    seq: Annotated[int | None, Query(ge=0)] = None,
    sim_time_ms: Annotated[int | None, Query(ge=0)] = None,
) -> ReplayStateView:
    return await replay.view_at(run_id, seq=seq, sim_time_ms=sim_time_ms)


@router.get("/runs/{run_id}/replay/events", response_model=EventPage)
async def replay_events(
    run_id: RunID,
    replay: Annotated[ReplayService, Depends(replay_service)],
    after_seq: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 1000,
    to_seq: Annotated[int | None, Query(ge=0)] = None,
) -> EventPage:
    return await replay.events_page(run_id, after_seq=after_seq, limit=limit, to_seq=to_seq)


@router.get("/runs/{run_id}/replay/agents/{agent_id}", response_model=AgentDetail)
async def replay_agent(
    run_id: RunID,
    agent_id: AgentID,
    replay: Annotated[ReplayService, Depends(replay_service)],
    at_seq: Annotated[int, Query(ge=0)] = 0,
    sim_time_ms: Annotated[int | None, Query(ge=0)] = None,
) -> AgentDetail:
    return await replay.agent_at(run_id, agent_id, at_seq=at_seq, sim_time_ms=sim_time_ms)


@router.websocket("/runs/{run_id}/updates")
async def updates(websocket: WebSocket, run_id: str) -> None:
    # Browser /ws prefix is stripped by the existing Vite/Nginx proxy.
    from app.bootstrap import build_queries
    from app.infrastructure.postgres.repositories import RunNotFound
    try:
        await build_queries(websocket.app.state.resources).state(run_id)
    except RunNotFound:
        await websocket.close(code=1008, reason="run not found")
        return
    manager = websocket.app.state.connections
    await manager.connect(run_id, websocket)
    try:
        while True:
            # Client messages are only keepalives, never world commands.
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(run_id, websocket)
