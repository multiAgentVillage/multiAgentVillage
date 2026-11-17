"""A's real PostgreSQL world boundary; opt in only on a migrated test database."""
import asyncio
from copy import deepcopy
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.application.command_processor import CommandProcessor, ProcessStatus
from app.config import Settings
from app.domain.commands import CommandEnvelope
from app.domain.configuration import default_config
from app.infrastructure.postgres.experiments import build_experiment_service
from app.infrastructure.postgres.models import AgentState, Base, CommandRecord, EventRecord, OutboxRecord, Run
from app.infrastructure.postgres.repositories import (
    PostgresCommandInbox, PostgresOutboxStore, PostgresReadService,
    PostgresTransactionalCommandWriter, PostgresUnitOfWork, RuntimeCommandCodec,
    receipt_from_record,
)
from app.infrastructure.postgres.runs import build_run_creation_service
from app.infrastructure.postgres.scheduler import PostgresSchedulerSource

if os.getenv("RUN_POSTGRES_TESTS") != "1":
    pytest.skip("requires RUN_POSTGRES_TESTS=1 and an independent test DB", allow_module_level=True)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def sandbox():
    url = Settings().sqlalchemy_url
    if not url.database or "test" not in url.database.lower():
        pytest.fail("W2 persistence tests require an independent test database")
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    prefix = "w2-world-" + uuid4().hex
    run_id = prefix + "-run"
    try:
        experiment = await build_experiment_service(sessions).create(prefix, "W2事务", default_config())
        config = experiment.experiment.config.to_dict()
        await build_run_creation_service(sessions).create(run_id, prefix)
        yield SimpleNamespace(
            sessions=sessions, run_id=run_id, config=config, prefix=prefix,
            inbox=PostgresCommandInbox(sessions), reads=PostgresReadService(sessions),
            processor=CommandProcessor(lambda: PostgresUnitOfWork(sessions), RuntimeCommandCodec()),
            source=PostgresSchedulerSource(sessions),
        )
    finally:
        async with sessions() as session, session.begin():
            for table in reversed(Base.metadata.sorted_tables):
                if "run_id" in table.c:
                    await session.execute(delete(table).where(table.c.run_id.like(prefix + "%")))
                elif "experiment_id" in table.c:
                    await session.execute(delete(table).where(table.c.experiment_id == prefix))
        await engine.dispose()


def envelope(sandbox, kind, payload=None, request_id=None):
    return CommandEnvelope(command_id="cmd-" + uuid4().hex, request_id=request_id or "req-" + uuid4().hex,
                           run_id=sandbox.run_id, type=kind, payload=payload or {})


async def submit(sandbox, kind, payload=None):
    command = envelope(sandbox, kind, payload)
    await sandbox.inbox.append(command)
    result = await sandbox.processor.process_next(sandbox.run_id)
    return command, result


async def start(sandbox):
    for kind in ("ValidateConfig", "StartRun"):
        _, result = await submit(sandbox, kind)
        assert result.status == ProcessStatus.APPLIED


def proposal(sandbox, *, action="MOVE", version=0, epoch=0, schedule=True):
    agent = sandbox.config["agents"][0]
    return {
        "run_epoch": epoch, "agent_plan_version": version,
        "resource_revisions": [["activity-room", 0]] if action == "MOVE" else [],
        "proposal": {"agent_id": agent["agent_id"], "action": action,
                     "target": "activity-room" if action == "MOVE" else None,
                     "source": "rule", "summary": "执行自己的日程", "memory_refs": []},
        "expires_at_sim_time_ms": 60000,
        "schedule_id": agent["schedule"][0]["schedule_id"] if schedule else None,
    }


async def test_lifecycle_control_priority_and_all_direct_result_receipts(sandbox):
    await start(sandbox)
    assert await sandbox.processor.advance_time(sandbox.run_id, 5000)
    move, result = await submit(sandbox, "ProposeAction", proposal(sandbox))
    assert len(result.event_ids) == 2
    move_receipt = await sandbox.inbox.append(move)
    assert move_receipt.result_event_ids == result.event_ids
    await sandbox.processor.advance_time(sandbox.run_id, 2000)
    await submit(sandbox, "PauseRun")
    assert not await sandbox.processor.advance_time(sandbox.run_id, 90000)
    pending = envelope(sandbox, "ProposeAction", proposal(sandbox, action="WAIT", version=1, schedule=False))
    await sandbox.inbox.append(pending)
    assert (await sandbox.processor.process_next(sandbox.run_id)).status == ProcessStatus.DEFERRED
    stop = envelope(sandbox, "StopRun")
    await sandbox.inbox.append(stop)
    stopped = await sandbox.processor.process_next(sandbox.run_id)
    assert stopped.command_id == stop.command_id and len(stopped.event_ids) == 2
    assert (await sandbox.inbox.append(stop)).result_event_ids == stopped.event_ids
    assert (await sandbox.processor.process_next(sandbox.run_id)).status == ProcessStatus.REJECTED
    async with sandbox.sessions() as session:
        run = await session.get(Run, sandbox.run_id)
        agent = await session.get(AgentState, (sandbox.run_id, sandbox.config["agents"][0]["agent_id"]))
        assert run.status == "FINISHED" and run.run_epoch == 1 and run.sim_time_ms == 7000
        assert agent.action_id is None and agent.location_id is None
        assert agent.position["x"] > 100
    events = await sandbox.reads.events_after(sandbox.run_id, 0, limit=100)
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    assert [event.type.value for event in events if event.causation_id == stop.command_id] == ["RunStopped", "ActionInterrupted"]


async def test_ten_distinct_duplicate_controls_and_ten_completion_retries(sandbox):
    await start(sandbox)
    for _ in range(10):
        _, result = await submit(sandbox, "StartRun")
        assert result.event_ids == ()
    await sandbox.processor.advance_time(sandbox.run_id, 5250)
    move = envelope(sandbox, "ProposeAction", proposal(sandbox))
    receipts = await asyncio.gather(*[sandbox.inbox.append(move.model_copy(update={"command_id": "cmd-" + uuid4().hex})) for _ in range(10)])
    assert len({item.command_id for item in receipts}) == 1
    applied = await sandbox.processor.process_next(sandbox.run_id)
    assert len(applied.event_ids) == 2
    await sandbox.processor.advance_time(sandbox.run_id, 10000)
    (due,) = await sandbox.source.due_actions(sandbox.run_id)
    await asyncio.gather(*[sandbox.source.enqueue_completion(due) for _ in range(10)])
    await asyncio.gather(*[sandbox.processor.process_next(sandbox.run_id) for _ in range(10)])
    async with sandbox.sessions() as session:
        agent = await session.get(AgentState, (sandbox.run_id, due.agent_id))
        assert agent.action_id is None and agent.location_id == "activity-room"
        assert agent.plan["completed_schedule_ids"] == [sandbox.config["agents"][0]["schedule"][0]["schedule_id"]]
        assert len(agent.state["completed_action_ids"]) == 1
        assert await session.scalar(select(func.count()).select_from(EventRecord).where(
            EventRecord.run_id == sandbox.run_id, EventRecord.type == "AgentArrived")) == 1
        assert await session.scalar(select(func.count()).select_from(CommandRecord).where(
            CommandRecord.run_id == sandbox.run_id, CommandRecord.type == "CompleteAction")) == 1
    receipt = await sandbox.inbox.append(due.command())
    assert receipt.status == "applied" and len(receipt.result_event_ids) == 1


async def test_outbox_failure_rolls_back_world_action_seq_and_input_result(sandbox, monkeypatch):
    await start(sandbox)
    await sandbox.processor.advance_time(sandbox.run_id, 5000)
    command = envelope(sandbox, "ProposeAction", proposal(sandbox))
    await sandbox.inbox.append(command)
    original = PostgresOutboxStore.add

    async def fail(self, events):
        await original(self, events)
        raise ConnectionError("injected after world and event writes")

    monkeypatch.setattr(PostgresOutboxStore, "add", fail)
    with pytest.raises(ConnectionError):
        await sandbox.processor.process_next(sandbox.run_id)
    async with sandbox.sessions() as session:
        run = await session.get(Run, sandbox.run_id)
        agent = await session.get(AgentState, (sandbox.run_id, sandbox.config["agents"][0]["agent_id"]))
        assert run.last_seq == 2 and agent.plan_version == 0 and agent.action_id is None
        assert (await session.get(CommandRecord, command.command_id)).status == "pending"
        assert await session.scalar(select(func.count()).select_from(OutboxRecord).where(OutboxRecord.run_id == sandbox.run_id)) == 2
    monkeypatch.setattr(PostgresOutboxStore, "add", original)
    assert (await sandbox.processor.process_next(sandbox.run_id)).status == ProcessStatus.APPLIED


async def test_rejection_trace_and_transactional_writer_rollback(sandbox):
    await start(sandbox)
    command = envelope(sandbox, "ProposeAction", proposal(sandbox, epoch=8))
    async with sandbox.sessions() as session:
        with pytest.raises(ConnectionError):
            async with session.begin():
                await PostgresTransactionalCommandWriter(session).append(command, "root-trace", "source-event")
                raise ConnectionError("task result could not commit")
    async with sandbox.sessions() as session:
        assert await session.get(CommandRecord, command.command_id) is None
    async with sandbox.sessions() as session, session.begin():
        await PostgresTransactionalCommandWriter(session).append(command, "root-trace", "source-event")
    result = await sandbox.processor.process_next(sandbox.run_id)
    assert result.status == ProcessStatus.REJECTED and len(result.event_ids) == 1
    (event,) = await sandbox.reads.events_after(sandbox.run_id, 2, limit=100)
    assert event.type.value == "ActionRejected" and event.payload["reason"] == "stale_epoch"
    assert event.correlation_id == "root-trace" and event.causation_id == command.command_id
    assert (await sandbox.inbox.append(command)).result_event_ids == (event.event_id,)


async def test_paused_deferred_proposal_cannot_delay_rejection_of_a_new_notice(sandbox):
    await start(sandbox)
    await submit(sandbox, "PauseRun")
    pending = envelope(sandbox, "ProposeAction", proposal(sandbox, action="WAIT"))
    await sandbox.inbox.append(pending)
    notice = envelope(sandbox, "PublishNotice", {"content": "暂停中不应生效"})
    await sandbox.inbox.append(notice)
    result = await sandbox.processor.process_next(sandbox.run_id)
    assert result.command_id == notice.command_id and result.status == ProcessStatus.REJECTED
    assert (await sandbox.inbox.append(notice)).status == "rejected"
    assert (await sandbox.processor.process_next(sandbox.run_id)).status == ProcessStatus.DEFERRED
    await submit(sandbox, "ResumeRun")
    await sandbox.processor.process_next(sandbox.run_id)
    assert all(event.type.value != "NoticePublished" for event in await sandbox.reads.events_after(sandbox.run_id, 0, limit=100))


async def test_full_receipt_reloads_status_even_when_callers_orm_record_is_stale(sandbox):
    command = envelope(sandbox, "ValidateConfig")
    await sandbox.inbox.append(command)
    async with sandbox.sessions() as session:
        stale_record = await session.get(CommandRecord, command.command_id)
        assert stale_record.status == "pending"
        await sandbox.processor.process_next(sandbox.run_id)
        receipt = await receipt_from_record(session, stale_record)
        assert receipt.status == "applied" and len(receipt.result_event_ids) == 1


@pytest.mark.parametrize("status", ["DRAFT", "READY", "RUNNING", "PAUSED"])
async def test_recovery_all_unfinished_states_is_idempotent_and_validates_before_resume(sandbox, status):
    async with sandbox.sessions() as session, session.begin():
        await session.execute(update(Run).where(Run.run_id == sandbox.run_id).values(status=status))
    first = await sandbox.processor.recover_run(sandbox.run_id)
    assert len(first.event_ids) == (0 if status == "PAUSED" else 1)
    assert (await sandbox.processor.recover_run(sandbox.run_id)).event_ids == ()
    invalid = deepcopy(sandbox.config)
    invalid["agents"][0]["initial_location_id"] = "missing"
    async with sandbox.sessions() as session, session.begin():
        await session.execute(update(Run).where(Run.run_id == sandbox.run_id).values(config_snapshot=invalid))
    _, rejected = await submit(sandbox, "ResumeRun")
    assert rejected.status == ProcessStatus.REJECTED
    async with sandbox.sessions() as session, session.begin():
        assert (await session.get(Run, sandbox.run_id)).status == "PAUSED"
        await session.execute(update(Run).where(Run.run_id == sandbox.run_id).values(config_snapshot=sandbox.config))
    _, resumed = await submit(sandbox, "ResumeRun")
    assert resumed.status == ProcessStatus.APPLIED
    events = await sandbox.reads.events_after(sandbox.run_id, 0, limit=100)
    assert events[-1].type.value == "RunStarted"
