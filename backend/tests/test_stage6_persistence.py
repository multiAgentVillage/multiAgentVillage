"""Real PostgreSQL persistence tests for Stage 6 (tsinghua-grid-v1, soft slots, info_text, replay).

Opt-in with RUN_POSTGRES_TESTS=1 against an independent migrated database whose name
contains 'test' (e.g. campus_test).
"""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.application.command_processor import CommandProcessor, ProcessStatus
from app.application.replay_service import ReplayService
from app.config import Settings
from app.domain.commands import CommandEnvelope, CommandKind
from app.domain.configuration import default_v3_config
from app.domain.maps import load_map_manifest
from app.infrastructure.postgres.archive import PostgresRunArchiveStore
from app.infrastructure.postgres.experiments import build_experiment_service
from app.infrastructure.postgres.models import (
    AgentProfile,
    AgentState,
    Experiment,
    LocationState,
    Memory,
    ModelCall,
    Run,
)
from app.infrastructure.postgres.replay import PostgresReplayStore
from app.infrastructure.postgres.repositories import (
    PostgresCommandInbox,
    PostgresUnitOfWork,
    RunNotFound,
    RuntimeCommandCodec,
)
from app.infrastructure.postgres.rule_context import build_rule_context_reader
from app.infrastructure.postgres.runs import build_run_creation_service
from app.infrastructure.postgres.workbench import PostgresWorkbenchQueries

if os.getenv("RUN_POSTGRES_TESTS") != "1":
    pytest.skip("requires RUN_POSTGRES_TESTS=1 and an independent migrated test DB", allow_module_level=True)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def stage6_pg():
    settings = Settings()
    url = settings.sqlalchemy_url
    if not url.database or "test" not in url.database.lower():
        pytest.fail("Stage 6 persistence tests require an independent test database containing 'test'")
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    prefix = f"stage6-{uuid4().hex[:10]}"
    created_runs: list[str] = []
    created_exps: list[str] = []

    async def create_run(*, preset: str = "tsinghua17_hybrid"):
        exp_id = f"{prefix}-exp-{len(created_exps)}"
        run_id = f"{prefix}-run-{len(created_runs)}"
        config = default_v3_config(preset=preset)
        exp_svc = build_experiment_service(sessions)
        await exp_svc.create(exp_id, f"Stage6测试-{len(created_exps)}", config)
        created_exps.append(exp_id)
        run_svc = build_run_creation_service(sessions)
        await run_svc.create(run_id, exp_id)
        created_runs.append(run_id)
        return exp_id, run_id

    yield sessions, create_run

    archive = PostgresRunArchiveStore(sessions)
    for rid in reversed(created_runs):
        async with sessions() as session, session.begin():
            run = await session.get(Run, rid)
            if run is not None and run.status == "RUNNING":
                run.status = "FINISHED"
        try:
            await archive.delete_run(rid)
        except RunNotFound:
            pass
    async with sessions() as session, session.begin():
        for eid in reversed(created_exps):
            await session.execute(delete(AgentProfile).where(AgentProfile.experiment_id == eid))
            await session.execute(delete(Experiment).where(Experiment.experiment_id == eid))
    await engine.dispose()


async def test_stage6_tsinghua17_postgres_creation_slots_readonly_info_and_replay_parity(stage6_pg):
    sessions, create_run = stage6_pg
    _exp_id, run_id = await create_run(preset="tsinghua17_hybrid")
    manifest = load_map_manifest("tsinghua-grid-v1")

    # 1. Verify persisted initial staggered bed positions in real PostgreSQL agent_states
    queries = PostgresWorkbenchQueries(sessions)
    initial_state = await queries.state(run_id)
    assert len(initial_state.agents) == 17
    by_name = {a.name: a for a in initial_state.agents}

    async with sessions() as session:
        rows = (await session.scalars(select(AgentState).where(AgentState.run_id == run_id))).all()
        by_id = {row.agent_id: row for row in rows}
    assert len(by_id) == 17
    dorm301 = {
        (row.position["tile_x"], row.position["tile_y"])
        for row in rows
        if row.location_id == "dorm-301-beds"
    }
    dorm302 = {
        (row.position["tile_x"], row.position["tile_y"])
        for row in rows
        if row.location_id == "dorm-302-beds"
    }
    dorm303 = {
        (row.position["tile_x"], row.position["tile_y"])
        for row in rows
        if row.location_id == "dorm-303-beds"
    }
    assert len(dorm301) == 4
    assert len(dorm302) == 4
    assert dorm303 == {(74, 4), (76, 4), (80, 4)}
    assert (80, 7) not in dorm303  # Stage 9 reserved cyan bed remains empty

    limu_id = by_name["李沐"].agent_id
    songqi_id = by_name["宋琪"].agent_id
    zhouning_id = by_name["周宁"].agent_id

    # 2. Run Validate -> Start -> multi-agent soft-slot MOVEs + zhou-ning to dorm-bulletin -> CompleteAction
    inbox = PostgresCommandInbox(sessions)
    processor = CommandProcessor(
        lambda: PostgresUnitOfWork(sessions),
        RuntimeCommandCodec(),
        snapshot_interval=3,
    )
    replay = ReplayService.from_source(PostgresReplayStore(sessions))

    async def send(kind: CommandKind, payload: dict | None = None):
        await inbox.append(CommandEnvelope(
            command_id=f"cmd-{uuid4().hex}",
            request_id=f"req-{uuid4().hex}",
            run_id=run_id,
            type=kind,
            payload=payload or {},
        ))
        return await processor.process_next(run_id)

    assert (await send(CommandKind.VALIDATE_CONFIG)).status == ProcessStatus.APPLIED
    assert (await send(CommandKind.START)).status == ProcessStatus.APPLIED

    live = await queries.state(run_id)
    async with sessions() as session:
        loc_rows = (await session.scalars(select(LocationState).where(LocationState.run_id == run_id))).all()
        revs = {loc.location_id: loc.resource_version for loc in loc_rows}
    agents_by_id = {a.agent_id: a for a in live.agents}

    for aid, target in (
        (limu_id, "canteen-dining-tables"),
        (songqi_id, "canteen-dining-tables"),
        (zhouning_id, "dorm-bulletin"),
    ):
        res = await send(CommandKind.PROPOSE_ACTION, {
            "run_epoch": live.run_epoch,
            "agent_plan_version": agents_by_id[aid].plan_version,
            "resource_revisions": [[target, revs[target]]],
            "expires_at_sim_time_ms": 60_000,
            "proposal": {
                "agent_id": aid,
                "action": "MOVE",
                "target": target,
                "source": "model",
                "summary": f"前往{target}",
            },
        })
        assert res.status == ProcessStatus.APPLIED

    moving_state = await queries.state(run_id)
    moving_map = {a.agent_id: a for a in moving_state.agents}
    max_end = max(
        moving_map[limu_id].action.ends_at_ms,
        moving_map[songqi_id].action.ends_at_ms,
        moving_map[zhouning_id].action.ends_at_ms,
    )
    assert await processor.advance_time(run_id, max_end + 100)

    for aid in (limu_id, songqi_id, zhouning_id):
        ag = moving_map[aid]
        res = await send(CommandKind.COMPLETE_ACTION, {
            "run_epoch": moving_state.run_epoch,
            "agent_id": aid,
            "action_id": ag.action.action_id,
            "agent_plan_version": ag.plan_version,
            "due_sim_time_ms": ag.action.ends_at_ms,
        })
        assert res.status == ProcessStatus.APPLIED

    arrived = await queries.state(run_id)
    arrived_map = {a.agent_id: a for a in arrived.agents}
    # Soft slots placed li-mu and song-qi on two distinct canteen chair slots
    canteen_slots = {(s.x, s.y) for s in manifest.spot("canteen-dining-tables").slots}
    p_limu = manifest.pixel_to_tile(arrived_map[limu_id].position.x, arrived_map[limu_id].position.y)
    p_songqi = manifest.pixel_to_tile(arrived_map[songqi_id].position.x, arrived_map[songqi_id].position.y)
    assert p_limu in canteen_slots and p_songqi in canteen_slots and p_limu != p_songqi

    # 3. Verify PostgresRuleContextReader populates read-only arena_environment_info without DB pollution
    reader = build_rule_context_reader(sessions, llm_enabled=False)
    ctx = await reader.load(run_id, zhouning_id)
    dorm_bulletin_info = manifest.spot("dorm-bulletin").info_text
    assert dorm_bulletin_info is not None
    assert any(dorm_bulletin_info in entry for entry in ctx.arena_environment_info)

    async with sessions() as session:
        bulletin_loc = (await session.scalars(select(LocationState).where(
            LocationState.run_id == run_id,
            LocationState.location_id == "dorm-bulletin",
        ))).one()
        assert bulletin_loc.state.get("notes") == []
        mem_rows = (await session.scalars(select(Memory).where(
            Memory.run_id == run_id,
            Memory.agent_id == zhouning_id,
        ))).all()
        assert all(dorm_bulletin_info not in m.content for m in mem_rows)

    # 4. Dynamic note + StopRun -> verify Stage 5 ReplayService parity with 0 model_calls
    res_wait = await send(CommandKind.PROPOSE_ACTION, {
        "run_epoch": arrived.run_epoch,
        "agent_plan_version": arrived_map[zhouning_id].plan_version,
        "resource_revisions": [],
        "expires_at_sim_time_ms": max_end + 60_000,
        "proposal": {
            "agent_id": zhouning_id,
            "action": "WAIT",
            "target": None,
            "source": "model",
            "summary": "更新宿舍公告栏",
            "activity_description": "张贴最新讲座日程",
            "duration_ms": 5_000,
            "location_note": "今晚大礼堂有建筑与AI跨学科讲座",
        },
    })
    assert res_wait.status == ProcessStatus.APPLIED
    assert (await send(CommandKind.STOP)).status == ProcessStatus.APPLIED

    live_final = await queries.state(run_id)
    meta = await replay.bootstrap(run_id)
    assert meta.map_id == "tsinghua-grid-v1"
    # Verify initial_state in ReplayMeta matches staggered Dorm 303 positions
    init_303 = {
        manifest.pixel_to_tile(a.position.x, a.position.y)
        for a in meta.initial_state.agents
        if a.location_id == "dorm-303-beds"
    }
    assert init_303 == {(74, 4), (76, 4), (80, 4)}

    replayed = await replay.view_at(run_id, seq=live_final.last_seq)
    live_agents = {a.agent_id: a for a in live_final.agents}
    replay_agents = {a.agent_id: a for a in replayed.state.agents}
    for aid in sorted(live_agents):
        assert replay_agents[aid].location_id == live_agents[aid].location_id
        assert replay_agents[aid].position == live_agents[aid].position

    live_notes = {l.location_id: l.notes for l in live_final.locations}
    replay_notes = {l.location_id: l.notes for l in replayed.state.locations}
    assert replay_notes == live_notes
    assert len(live_notes["dorm-bulletin"]) == 1

    async with sessions() as session:
        model_call_count = (await session.scalar(
            select(func.count()).select_from(ModelCall).where(ModelCall.run_id == run_id)
        )) or 0
    assert model_call_count == 0
