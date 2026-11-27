"""Real PostgreSQL integration tests for Stage 1 (v3 grid map, actions, 0004 migration)."""
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.application.command_processor import CommandProcessor, ProcessStatus
from app.config import Settings
from app.domain.commands import CommandEnvelope
from app.domain.configuration import default_v3_config
from app.infrastructure.postgres.experiments import build_experiment_service
from app.infrastructure.postgres.models import (
    Activity, AgentState, Base, EventRecord, LocationState, ModelCall, Run,
)
from app.infrastructure.postgres.repositories import (
    PostgresCommandInbox, PostgresReadService, PostgresUnitOfWork, RuntimeCommandCodec,
)
from app.infrastructure.postgres.runs import build_run_creation_service
from app.infrastructure.postgres.scheduler import PostgresSchedulerSource
from app.infrastructure.postgres.workbench import PostgresWorkbenchQueries

if os.getenv("RUN_POSTGRES_TESTS") != "1":
    pytest.skip("requires RUN_POSTGRES_TESTS=1 and an independent migrated test DB", allow_module_level=True)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def v3_sandbox():
    url = Settings().sqlalchemy_url
    if not url.database or "test" not in url.database.lower():
        pytest.fail("v3 persistence tests require an independent test database")
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    prefix = f"v3-stage1-{uuid4().hex}"
    run_id = f"{prefix}-run"
    try:
        experiments = build_experiment_service(sessions)
        runs = build_run_creation_service(sessions)
        created = await experiments.create(prefix, "Stage1真实库验证", default_v3_config())
        config = created.experiment.config.to_dict()
        await runs.create(run_id, prefix)
        by_name = {agent["name"]: agent["agent_id"] for agent in config["agents"]}
        yield SimpleNamespace(
            sessions=sessions,
            prefix=prefix,
            run_id=run_id,
            config=config,
            by_name=by_name,
            inbox=PostgresCommandInbox(sessions),
            reads=PostgresReadService(sessions),
            queries=PostgresWorkbenchQueries(sessions),
            processor=CommandProcessor(lambda: PostgresUnitOfWork(sessions), RuntimeCommandCodec()),
            source=PostgresSchedulerSource(sessions),
        )
    finally:
        async with sessions() as session, session.begin():
            for table in reversed(Base.metadata.sorted_tables):
                if "run_id" in table.c:
                    await session.execute(delete(table).where(table.c.run_id.like(prefix + "%")))
                elif "experiment_id" in table.c:
                    await session.execute(delete(table).where(table.c.experiment_id.like(prefix + "%")))
        await engine.dispose()


async def submit(sandbox, kind: str, payload: dict | None = None):
    env = CommandEnvelope(
        command_id=f"cmd-{uuid4().hex}",
        request_id=f"req-{uuid4().hex}",
        run_id=sandbox.run_id,
        type=kind,
        payload=payload or {},
    )
    await sandbox.inbox.append(env)
    result = await sandbox.processor.process_next(sandbox.run_id)
    return env, result


async def test_v3_run_creation_budget_sync_and_no_grids_in_snapshot_or_view(v3_sandbox):
    async with v3_sandbox.sessions() as session:
        run = await session.get(Run, v3_sandbox.run_id)
        assert run.max_model_requests == 2000
        assert run.max_input_tokens_per_call == 3000
        assert run.max_output_tokens_per_call == 400
        assert "collision_grid" not in run.config_snapshot
        assert "arena_grid" not in run.config_snapshot
        loc = await session.get(LocationState, (v3_sandbox.run_id, "library-desk-1"))
        assert loc.state["arena_id"] == "library-hall"
        assert loc.state["sector_id"] == "library"
        assert loc.state["tile"] == {"x": 27, "y": 8}
        assert loc.state["notes"] == []
        lin = await session.get(AgentState, (v3_sandbox.run_id, v3_sandbox.by_name["林夏"]))
        assert lin.position["tile_x"] == 27 and lin.position["tile_y"] == 8
        assert lin.position["arena_id"] == "library-hall"

    view = await v3_sandbox.queries.state(v3_sandbox.run_id)
    dumped = view.model_dump(mode="json")
    assert dumped["map_id"] == "campus-grid-v1"
    assert dumped["budget"] == {"used": 0, "reserved": 0, "max": 2000}
    assert "collision_grid" not in dumped
    assert "arena_grid" not in dumped
    assert len(view.locations) == 26
    assert len(view.agents) == 8


async def test_v3_end_to_end_move_talk_wait_notes_join_activity_and_action_completed(v3_sandbox):
    for kind in ("ValidateConfig", "StartRun"):
        _, res = await submit(v3_sandbox, kind)
        assert res.status == ProcessStatus.APPLIED

    lin_id = v3_sandbox.by_name["林夏"]      # library-desk-1 (library-hall)
    sun_id = v3_sandbox.by_name["孙可"]      # library-desk-2 (library-hall)
    zhou_id = v3_sandbox.by_name["周宁"]     # activity-table (activity-room)
    wang_id = v3_sandbox.by_name["王悦"]     # dorm-lounge

    # 1. Model MOVE via A* for 王悦 -> cafeteria-counter
    _, move_res = await submit(v3_sandbox, "ProposeAction", {
        "run_epoch": 0,
        "agent_plan_version": 0,
        "resource_revisions": [["cafeteria-counter", 0]],
        "proposal": {
            "agent_id": wang_id,
            "action": "MOVE",
            "target": "cafeteria-counter",
            "source": "model",
            "summary": "去食堂吃午饭",
            "emoji": "🍜",
        },
        "expires_at_sim_time_ms": 60000,
    })
    assert move_res.status == ProcessStatus.APPLIED and len(move_res.event_ids) == 2

    # 2. TALK Turn 1 between 林夏 and 孙可 (same arena library-hall, dist=4)
    _, talk1_res = await submit(v3_sandbox, "ProposeAction", {
        "run_epoch": 0,
        "agent_plan_version": 0,
        "resource_revisions": [],
        "proposal": {
            "agent_id": lin_id,
            "action": "TALK",
            "target": sun_id,
            "source": "model",
            "summary": "通知读书会地点",
            "message": "读书会还在活动室圆桌吗？",
            "end_conversation": False,
            "emoji": "💬",
        },
        "expires_at_sim_time_ms": 60000,
    })
    assert talk1_res.status == ProcessStatus.APPLIED and len(talk1_res.event_ids) == 3

    # 3. Timed WAIT with location_note for 周宁 at activity-table
    _, wait_res = await submit(v3_sandbox, "ProposeAction", {
        "run_epoch": 0,
        "agent_plan_version": 0,
        "resource_revisions": [],
        "proposal": {
            "agent_id": zhou_id,
            "action": "WAIT",
            "target": None,
            "source": "model",
            "summary": "布置活动室",
            "activity_description": "整理读书会资料",
            "emoji": "📋",
            "duration_ms": 3000,
            "location_note": "圆桌已摆放读书会讲义",
        },
        "expires_at_sim_time_ms": 60000,
    })
    assert wait_res.status == ProcessStatus.APPLIED and len(wait_res.event_ids) == 2

    # Advance 4000ms -> 周宁's WAIT (3000ms) & 林夏's TALK Turn 1 (4000ms) both due!
    assert await v3_sandbox.processor.advance_time(v3_sandbox.run_id, 4000)
    due = await v3_sandbox.source.due_actions(v3_sandbox.run_id)
    assert {item.agent_id for item in due} == {lin_id, zhou_id}
    for action in due:
        await v3_sandbox.source.enqueue_completion(action)
    for _ in range(len(due)):
        res = await v3_sandbox.processor.process_next(v3_sandbox.run_id)
        assert res.status == ProcessStatus.APPLIED

    # Verify ActionCompleted persisted (proves 0004 ck_events_type CHECK constraint works!)
    # and location_note persisted with resource_version=1
    async with v3_sandbox.sessions() as session:
        completed_events = (await session.scalars(select(EventRecord).where(
            EventRecord.run_id == v3_sandbox.run_id, EventRecord.type == "ActionCompleted",
        ))).all()
        assert len(completed_events) == 2
        assert {e.payload["type"] for e in completed_events} == {"TALK", "WAIT"}
        conv_id = next(e.payload["conversation_id"] for e in completed_events if e.payload["type"] == "TALK")
        loc = await session.get(LocationState, (v3_sandbox.run_id, "activity-table"))
        assert loc.resource_version == 1
        assert loc.state["notes"][0]["text"] == "圆桌已摆放读书会讲义"
        # Zero LLM calls in Stage 1
        assert (await session.scalars(select(ModelCall).where(ModelCall.run_id == v3_sandbox.run_id))).all() == []

    # 4. In inter-turn gap, sun-ke replies Turn 2 with end_conversation=True
    _, talk2_res = await submit(v3_sandbox, "ProposeAction", {
        "run_epoch": 0,
        "agent_plan_version": 0,
        "resource_revisions": [],
        "proposal": {
            "agent_id": sun_id,
            "action": "TALK",
            "target": lin_id,
            "source": "model",
            "summary": "回复地点确认",
            "conversation_id": conv_id,
            "message": "是的，我一会儿也过去！",
            "end_conversation": True,
        },
        "expires_at_sim_time_ms": 60000,
    })
    assert talk2_res.status == ProcessStatus.APPLIED

    # 5. 周宁 joins reading-club activity
    _, join_res = await submit(v3_sandbox, "ProposeAction", {
        "run_epoch": 0,
        "agent_plan_version": 1,
        "resource_revisions": [],
        "proposal": {
            "agent_id": zhou_id,
            "action": "JOIN_ACTIVITY",
            "target": "reading-club",
            "source": "model",
            "summary": "开始主持读书会",
            "activity_description": "社团读书会开场",
            "emoji": "📖",
            "duration_ms": 4000,
        },
        "expires_at_sim_time_ms": 60000,
    })
    assert join_res.status == ProcessStatus.APPLIED

    # Verify Activity.participants & AgentState.activity_id & Workbench RunView
    async with v3_sandbox.sessions() as session:
        act = await session.get(Activity, (v3_sandbox.run_id, "reading-club"))
        assert act.participants == [zhou_id]
        zhou_state = await session.get(AgentState, (v3_sandbox.run_id, zhou_id))
        assert zhou_state.activity_id == "reading-club"

    view = await v3_sandbox.queries.state(v3_sandbox.run_id)
    zhou_view = next(a for a in view.agents if a.agent_id == zhou_id)
    assert zhou_view.emoji == "📖"
    assert zhou_view.activity_description == "社团读书会开场"
    act_loc_view = next(loc for loc in view.locations if loc.location_id == "activity-table")
    assert len(act_loc_view.notes) == 1

    # Advance 4000ms -> Turn 2 & JOIN_ACTIVITY complete; also advance enough for 王悦 to arrive
    assert await v3_sandbox.processor.advance_time(v3_sandbox.run_id, 30000)
    due2 = await v3_sandbox.source.due_actions(v3_sandbox.run_id)
    assert {item.agent_id for item in due2} == {sun_id, zhou_id, wang_id}
    for action in due2:
        await v3_sandbox.source.enqueue_completion(action)
    for _ in range(len(due2)):
        assert (await v3_sandbox.processor.process_next(v3_sandbox.run_id)).status == ProcessStatus.APPLIED

    async with v3_sandbox.sessions() as session:
        wang = await session.get(AgentState, (v3_sandbox.run_id, wang_id))
        assert wang.location_id == "cafeteria-counter" and wang.action_id is None
        zhou = await session.get(AgentState, (v3_sandbox.run_id, zhou_id))
        assert zhou.activity_id is None and zhou.action_id is None
        sun = await session.get(AgentState, (v3_sandbox.run_id, sun_id))
        assert sun.state.get("chatting_with") is None
