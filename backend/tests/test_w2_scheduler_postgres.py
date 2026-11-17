"""Real PostgreSQL checks for A's scheduler input and scoped rule-context reader."""
import asyncio
from datetime import datetime, timezone
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.domain.configuration import default_config
from app.infrastructure.postgres.models import (
    AgentState, Base, CommandRecord, EventRecord, Experiment, LocationState, Memory, Run,
)
from app.infrastructure.postgres.rule_context import PostgresRuleContextReader, RuleActorNotFound
from app.infrastructure.postgres.scheduler import PostgresSchedulerSource

if os.getenv("RUN_POSTGRES_TESTS") != "1":
    pytest.skip("requires RUN_POSTGRES_TESTS=1 and an independent migrated test DB", allow_module_level=True)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def sandbox():
    url = Settings().sqlalchemy_url
    if not url.database or "test" not in url.database.lower():
        pytest.fail("scheduler tests require an independent test database")
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid4().hex
    experiment_id, run_id = f"scheduler-exp-{suffix}", f"scheduler-run-{suffix}"
    config = default_config()
    event_ids = tuple(f"scheduler-event-{suffix}-{index}" for index in range(3))
    try:
        async with sessions() as session, session.begin():
            session.add(Experiment(experiment_id=experiment_id, name="A调度测试", config=config))
            await session.flush()
            session.add(Run(run_id=run_id, experiment_id=experiment_id, status="RUNNING",
                            config_snapshot=config, last_seq=2, sim_time_ms=5000))
            await session.flush()
            session.add_all([LocationState(run_id=run_id, location_id=item["location_id"], name=item["name"],
                                           state={"position": item["position"]}) for item in config["locations"]])
            await session.flush()
            session.add_all([
                AgentState(run_id=run_id, agent_id="chen-yu", location_id="teaching-building", plan_version=4,
                           plan={"completed_schedule_ids": []}),
                AgentState(run_id=run_id, agent_id="lin-xia", location_id="library"),
            ])
            session.add_all([EventRecord(event_id=event_id, run_id=run_id, seq=index + 1,
                                         type="NoticePublished", sim_time_ms=1000, schema_version=1,
                                         occurred_at=datetime.now(timezone.utc), correlation_id="root",
                                         causation_id="notice-command", payload={"content": "test"})
                             for index, event_id in enumerate(event_ids)])
            await session.flush()
            session.add_all([
                Memory(memory_id=f"{suffix}-own", run_id=run_id, agent_id="chen-yu", source_event_id=event_ids[0],
                       sim_time_ms=1000, content="self-visible"),
                Memory(memory_id=f"{suffix}-other", run_id=run_id, agent_id="lin-xia", source_event_id=event_ids[0],
                       sim_time_ms=1000, content="other-actor-secret"),
                Memory(memory_id=f"{suffix}-future-seq", run_id=run_id, agent_id="chen-yu", source_event_id=event_ids[2],
                       sim_time_ms=1000, content="beyond-world-seq"),
                Memory(memory_id=f"{suffix}-future-sim", run_id=run_id, agent_id="chen-yu", source_event_id=event_ids[1],
                       sim_time_ms=9000, content="beyond-world-time"),
            ])
        yield SimpleNamespace(engine=engine, sessions=sessions, run_id=run_id, config=config, event_ids=event_ids)
    finally:
        async with sessions() as session, session.begin():
            for table in reversed(Base.metadata.sorted_tables):
                if "run_id" in table.c:
                    await session.execute(delete(table).where(table.c.run_id == run_id))
                elif "experiment_id" in table.c:
                    await session.execute(delete(table).where(table.c.experiment_id == experiment_id))
        await engine.dispose()


async def test_context_exposes_only_own_memories_and_consistent_public_input(sandbox):
    context = await PostgresRuleContextReader(sandbox.sessions).load(sandbox.run_id, "chen-yu")
    assert context.visible_facts == ("self-visible",)
    assert context.context_event_seq == 2 and context.sim_time_ms == 5000
    assert context.agent_plan_version == 4 and context.model_allowed is False
    assert context.current_action is None and context.location_id == "teaching-building"
    assert context.schedule[0].schedule_id == "chen-yu-1"
    assert len(context.known_locations) == len(context.resource_revisions) == 5
    with pytest.raises(RuleActorNotFound):
        await PostgresRuleContextReader(sandbox.sessions).load(sandbox.run_id, "outsider")


async def test_scheduler_discovers_running_without_pending_and_draft_with_pending(sandbox):
    source = PostgresSchedulerSource(sandbox.sessions)
    assert sandbox.run_id in {state.run_id for state in await source.discover()}
    async with sandbox.sessions() as session, session.begin():
        await session.execute(update(Run).where(Run.run_id == sandbox.run_id).values(status="DRAFT"))
    assert sandbox.run_id not in {state.run_id for state in await source.discover()}
    async with sandbox.sessions() as session, session.begin():
        session.add(CommandRecord(command_id=f"control-{uuid4()}", request_id=f"request-{uuid4()}",
                                  run_id=sandbox.run_id, type="ValidateConfig", payload={}, correlation_id="root"))
    assert sandbox.run_id in {state.run_id for state in await source.discover()}
    assert sandbox.run_id in await source.unfinished_run_ids()


async def test_due_action_has_real_causal_source_and_idempotent_transactional_input(sandbox):
    segment = sandbox.config["routes"][4]
    action_id, source_event = f"action-{uuid4()}", f"action-event-{uuid4()}"
    async with sandbox.sessions() as session, session.begin():
        await session.execute(update(Run).where(Run.run_id == sandbox.run_id).values(last_seq=4, sim_time_ms=15000))
        await session.execute(update(AgentState).where(
            AgentState.run_id == sandbox.run_id, AgentState.agent_id == "chen-yu",
        ).values(action_id=action_id, action_type="MOVE", action_started_at_ms=5000, action_ends_at_ms=15000,
                 action_payload={"from_location_id": "teaching-building", "to_location_id": "activity-room",
                                 "segments": [{"route_id": segment["route_id"], "path": segment["path"],
                                               "duration_ms": segment["duration_ms"]}]}))
        session.add(EventRecord(event_id=source_event, run_id=sandbox.run_id, seq=4, type="ActionStarted",
                                sim_time_ms=5000, schema_version=1, occurred_at=datetime.now(timezone.utc),
                                correlation_id="original-root", causation_id="proposal-command",
                                payload={"action_id": action_id}))
    source = PostgresSchedulerSource(sandbox.sessions)
    action, = await source.due_actions(sandbox.run_id)
    assert action.source_event_id == source_event and action.correlation_id == "original-root"
    assert action.agent_plan_version == 4
    context = await PostgresRuleContextReader(sandbox.sessions).load(sandbox.run_id, "chen-yu")
    assert context.current_action.action_id == action_id
    async with sandbox.sessions() as session, session.begin():
        await session.execute(update(Run).where(Run.run_id == sandbox.run_id).values(status="FINISHED", run_epoch=1))
    await source.enqueue_completion(action)
    async with sandbox.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(CommandRecord).where(
            CommandRecord.run_id == sandbox.run_id,
        )) == 0
    async with sandbox.sessions() as session, session.begin():
        await session.execute(update(Run).where(Run.run_id == sandbox.run_id).values(status="RUNNING", run_epoch=0))
    await asyncio.gather(*(source.enqueue_completion(action) for _ in range(10)))
    async with sandbox.sessions() as session:
        records = (await session.scalars(select(CommandRecord).where(CommandRecord.run_id == sandbox.run_id))).all()
        assert len(records) == 1
        assert records[0].correlation_id == "original-root" and records[0].causation_id == source_event
        assert records[0].request_id == action.command().request_id


async def test_context_holds_run_shared_lock_until_actor_and_map_are_read(sandbox):
    between_queries, release_reader = asyncio.Event(), asyncio.Event()
    writer_pid = asyncio.get_running_loop().create_future()

    class PausingSession(AsyncSession):
        async def scalars(self, statement, *args, **kwargs):
            entities = [item.get("entity") for item in getattr(statement, "column_descriptions", ())]
            if LocationState in entities:
                between_queries.set()
                await release_reader.wait()
            return await super().scalars(statement, *args, **kwargs)

    async def writer():
        async with sandbox.sessions() as session, session.begin():
            writer_pid.set_result(await session.scalar(select(func.pg_backend_pid())))
            await session.scalars(select(Run).where(Run.run_id == sandbox.run_id).with_for_update())
            await session.execute(update(Run).where(Run.run_id == sandbox.run_id).values(sim_time_ms=6000))
            await session.execute(update(AgentState).where(
                AgentState.run_id == sandbox.run_id, AgentState.agent_id == "chen-yu",
            ).values(location_id="library", plan_version=5))

    reader = PostgresRuleContextReader(async_sessionmaker(sandbox.engine, class_=PausingSession, expire_on_commit=False))
    reader_task = asyncio.create_task(reader.load(sandbox.run_id, "chen-yu"))
    writer_task = None
    try:
        await asyncio.wait_for(between_queries.wait(), timeout=5)
        writer_task = asyncio.create_task(writer())
        pid = await asyncio.wait_for(writer_pid, timeout=5)
        async with sandbox.sessions() as session:
            deadline = asyncio.get_running_loop().time() + 5
            while asyncio.get_running_loop().time() < deadline:
                if await session.scalar(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}):
                    break
                await asyncio.sleep(0.01)
            else:
                pytest.fail("writer did not wait for context's shared Run lock")
        release_reader.set()
        before = await asyncio.wait_for(reader_task, timeout=5)
        await asyncio.wait_for(writer_task, timeout=5)
        after = await PostgresRuleContextReader(sandbox.sessions).load(sandbox.run_id, "chen-yu")
        assert (before.sim_time_ms, before.agent_plan_version, before.location_id) == (5000, 4, "teaching-building")
        assert (after.sim_time_ms, after.agent_plan_version, after.location_id) == (6000, 5, "library")
    finally:
        release_reader.set()
        await asyncio.wait_for(asyncio.gather(
            *(task for task in (reader_task, writer_task) if task is not None), return_exceptions=True,
        ), timeout=5)
