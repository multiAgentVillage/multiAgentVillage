"""Real PostgreSQL tests for independent observation and durable rule processing."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.simulation.command_processor import CommandProcessor, ProcessStatus
from app.cognition.decision_service import DecisionService
from app.cognition.rule_jobs import RuleJobWorker
from app.cognition.observers import RuleDecisionObserver
from app.config import Settings
from app.simulation.commands import CommandEnvelope
from app.experiments.configuration import default_config
from app.simulation.events import EventType
from app.cognition.decision_reads import DecisionReadService
from app.experiments.store import build_experiment_service
from app.kernel.models import AgentState, Base, CommandRecord, ConsumerReceipt, DecisionJob, ModelCall, Run
from app.simulation.repositories import (
    PostgresCommandInbox, PostgresReadService, PostgresTransactionalCommandWriter, PostgresUnitOfWork, RuntimeCommandCodec,
)
from app.cognition.rule_context_store import PostgresRuleContextReader
from app.cognition.rule_jobs_store import PostgresRuleJobStore, RULE_EVENTS
from app.simulation.runs_store import build_run_creation_service
from app.simulation.scheduler_store import PostgresSchedulerSource
from app.platform.transport import EventHub, reconcile_once

if os.getenv("RUN_POSTGRES_TESTS") != "1":
    pytest.skip("requires RUN_POSTGRES_TESTS=1 and an independent migrated test DB", allow_module_level=True)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def rule_run():
    url = Settings().sqlalchemy_url
    if not url.database or "test" not in url.database.lower():
        pytest.fail("Rule job tests need an isolated database whose name contains test")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    experiment_id, run_id = f"rule-exp-{uuid4().hex}", f"rule-run-{uuid4().hex}"
    data = await build_experiment_service(sessions).create(experiment_id, "规则事务测试", default_config())
    await build_run_creation_service(sessions).create(run_id, experiment_id)
    config = data.experiment.config.to_dict()
    jobs = PostgresRuleJobStore(sessions, command_writer_factory=lambda s: PostgresTransactionalCommandWriter(s))
    reader = PostgresRuleContextReader(sessions)
    processor = CommandProcessor(lambda: PostgresUnitOfWork(sessions), RuntimeCommandCodec())
    try:
        yield SimpleNamespace(
            run_id=run_id, chen=next(row["agent_id"] for row in config["agents"] if row["name"] == "陈宇"),
            sessions=sessions, inbox=PostgresCommandInbox(sessions), reads=PostgresReadService(sessions),
            source=PostgresSchedulerSource(sessions), jobs=jobs, reader=reader, processor=processor,
            worker=RuleJobWorker(jobs, reader, DecisionService()),
        )
    finally:
        try:
            async with sessions.begin() as session:
                for table in reversed(Base.metadata.sorted_tables):
                    if "run_id" in table.c:
                        await session.execute(delete(table).where(table.c.run_id == run_id))
                    elif "experiment_id" in table.c:
                        await session.execute(delete(table).where(table.c.experiment_id == experiment_id))
        finally:
            await engine.dispose()


async def control(run, kind):
    command = CommandEnvelope(
        command_id=f"cmd-{uuid4().hex}", request_id=f"req-{uuid4().hex}", run_id=run.run_id, type=kind, payload={},
    )
    await run.inbox.append(command)
    result = await run.processor.process_next(run.run_id)
    assert result.status is ProcessStatus.APPLIED
    events = await run.reads.events_after(run.run_id, 0, limit=200)
    return next(event for event in events if event.event_id == result.event_ids[0])


async def start(run):
    await control(run, "ValidateConfig")
    return await control(run, "StartRun")


async def drain(run):
    while (await run.processor.process_next(run.run_id)).status not in (ProcessStatus.IDLE, ProcessStatus.DEFERRED):
        pass


async def count(run, model, *conditions):
    async with run.sessions() as session:
        return await session.scalar(select(func.count()).select_from(model).where(model.run_id == run.run_id, *conditions))


async def test_duplicate_delivery_to_move_and_arrival_from_wait_wakeup(rule_run):
    run = rule_run
    started = await start(run)
    outcomes = await asyncio.gather(*(run.jobs.observe(started) for _ in range(10)))
    assert sum(outcomes) == 1
    assert await count(run, ConsumerReceipt, ConsumerReceipt.consumer_name == RuleDecisionObserver.observer_id) == 1
    assert await count(run, DecisionJob) == 8
    assert await run.worker.process_once() == 8
    await drain(run)
    async with run.sessions() as session:
        chen = await session.get(AgentState, (run.run_id, run.chen))
        assert chen.plan["next_evaluation_at_sim_time_ms"] == 5000 and chen.action_id is None
    await run.processor.advance_time(run.run_id, 4999)
    assert await run.jobs.wake_due() == 0
    await control(run, "PauseRun")
    assert await run.jobs.wake_due() == 0 and await run.jobs.claim() is None
    await control(run, "ResumeRun")
    await run.processor.advance_time(run.run_id, 250)
    assert sum(await asyncio.gather(*(run.jobs.wake_due() for _ in range(10)))) == 1
    assert await run.worker.process_once() == 1
    await drain(run)
    events = await run.reads.events_after(run.run_id, 0, limit=200)
    move = next(event for event in events if event.type is EventType.ACTION_STARTED and event.payload["agent_id"] == run.chen)
    assert move.sim_time_ms == 5249 and move.payload["ends_at_ms"] - move.sim_time_ms == 10000
    async with run.sessions() as session:
        cmd = await session.get(CommandRecord, move.causation_id)
        source = next(event for event in events if event.event_id == cmd.causation_id)
        assert source.type is EventType.DECISION_RECORDED and source.payload["action"] == "WAIT"
        assert await session.scalar(select(DecisionJob.job_id).where(DecisionJob.task_key.like("wake:%"),
                                                                    DecisionJob.run_id == run.run_id)) is not None
    await run.processor.advance_time(run.run_id, 10033)
    due = next(action for action in await run.source.due_actions(run.run_id) if action.agent_id == run.chen)
    await run.source.enqueue_completion(due)
    await drain(run)
    events = await run.reads.events_after(run.run_id, 0, limit=200)
    arrived = [event for event in events if event.type is EventType.AGENT_ARRIVED and event.payload["agent_id"] == run.chen]
    assert len(arrived) == 1 and arrived[0].sim_time_ms - move.payload["ends_at_ms"] == 33
    assert arrived[0].payload["action_id"] == move.payload["action_id"]
    assert await count(run, ModelCall) == 0


async def test_worker_wakes_a_moving_actor_and_only_the_new_destination_gets_an_arrival(rule_run):
    run = rule_run
    async with run.sessions.begin() as session:
        record = await session.get(Run, run.run_id)
        config = {**record.config_snapshot}
        config["agents"] = [
            {**actor, "schedule": [
                {"schedule_id": "library", "at_sim_time_ms": 3000, "target_location_id": "library"},
                {"schedule_id": "dorm", "at_sim_time_ms": 4000, "target_location_id": "dormitory"},
            ] if actor["agent_id"] == run.chen else []}
            for actor in config["agents"]
        ]
        record.config_snapshot = config
    await run.jobs.observe(await start(run))
    await run.worker.process_once()
    await drain(run)

    async def moves():
        return [event for event in await run.reads.events_after(run.run_id, 0, limit=200)
                if event.type is EventType.ACTION_STARTED and event.payload["agent_id"] == run.chen]

    await run.processor.advance_time(run.run_id, 3000)
    assert await run.worker.process_once() == 1
    await drain(run)
    (first,) = await moves()
    await run.processor.advance_time(run.run_id, 999)
    assert await run.worker.process_once() == 0
    await run.processor.advance_time(run.run_id, 1)
    assert sum(await asyncio.gather(*(run.jobs.wake_due() for _ in range(5)))) == 1
    assert await run.worker.process_once() == 1
    await drain(run)
    _, redirected = await moves()
    assert redirected.payload["replaces_action_id"] == first.payload["action_id"]
    assert redirected.payload["to_location_id"] == "dormitory"
    await run.processor.advance_time(run.run_id, redirected.payload["ends_at_ms"] - 4000)
    (due,) = await run.source.due_actions(run.run_id)
    await run.source.enqueue_completion(due)
    await drain(run)
    arrived = [event for event in await run.reads.events_after(run.run_id, 0, limit=200)
               if event.type is EventType.AGENT_ARRIVED]
    assert [event.payload["location_id"] for event in arrived] == ["dormitory"]


async def change_job(run, job_id, **values):
    async with run.sessions.begin() as session:
        await session.execute(update(DecisionJob).where(DecisionJob.job_id == job_id).values(**values))


async def test_lease_expiry_excludes_stale_claim_and_bounds_technical_retry(rule_run):
    run = rule_run
    await run.jobs.observe(await start(run))
    first = await run.jobs.claim()
    assert first and first.attempt == 1
    context = await run.reader.load(first.run_id, first.agent_id)
    assert await run.jobs.record_context(first, context)
    past = datetime.now(timezone.utc) - timedelta(seconds=5)
    await change_job(run, first.job_id, lease_expires_at=past)
    proposal = await DecisionService().decide(context)
    assert not await run.jobs.complete(first, context, proposal)
    assert not await run.jobs.fail(first, "old_claim")
    # A replacement worker discovers the expired lease. Backoff is computed
    # by the store and explicitly elapsed here to avoid wall-clock sleeps.
    restart = PostgresRuleJobStore(run.sessions, command_writer_factory=lambda s: PostgresTransactionalCommandWriter(s))
    await restart.claim()
    async with run.sessions() as session:
        expired = await session.get(DecisionJob, first.job_id)
        assert expired.status == "pending" and expired.error_code == "lease_expired"
        assert expired.next_attempt_at > datetime.now(timezone.utc)
    await change_job(run, first.job_id, next_attempt_at=past)
    second = await restart.claim()
    assert second.job_id == first.job_id and second.attempt == 2 and second.token != first.token
    assert await restart.fail(second, "injected_failure")
    async with run.sessions() as session:
        record = await session.get(DecisionJob, first.job_id)
        assert record.status == "pending" and record.next_attempt_at >= datetime.now(timezone.utc) + timedelta(seconds=1)
    await change_job(run, first.job_id, next_attempt_at=past)
    third = await restart.claim()
    assert third.job_id == first.job_id and third.attempt == 3
    assert await restart.fail(third, "injected_failure")
    async with run.sessions() as session:
        failed = await session.get(DecisionJob, first.job_id)
        assert failed.status == "failed" and failed.result["error_code"] == "injected_failure"
    assert await count(run, CommandRecord, CommandRecord.request_id == f"proposal:{first.job_id}") == 0
    assert (await DecisionReadService(run.sessions).agent_status(run.run_id, first.agent_id)).status == "failed"
    assert await restart.retry_failed(first.job_id)
    await change_job(run, first.job_id, next_attempt_at=past)
    reset = await restart.claim()
    assert reset.job_id == first.job_id and reset.attempt == 1


async def test_atomic_proposal_write_and_stimulus_preserves_recorded_context(rule_run, monkeypatch):
    run = rule_run
    source = await start(run)
    await run.jobs.observe(source)
    claim = await run.jobs.claim()
    context = await run.reader.load(claim.run_id, claim.agent_id)
    await run.jobs.record_context(claim, context)
    await control(run, "PauseRun")
    resumed = await control(run, "ResumeRun")
    await run.jobs.observe(resumed)
    async with run.sessions() as session:
        row = await session.get(DecisionJob, claim.job_id)
        assert row.needs_reevaluation
        assert row.input_context["pending_stimulus"] == {
            "event_id": resumed.event_id, "event_seq": resumed.seq, "correlation_id": resumed.correlation_id,
        }
        assert row.input_context["context"] == context.model_dump(mode="json")
    original = PostgresTransactionalCommandWriter.append

    async def broken(self, *args, **kwargs):
        await original(self, *args, **kwargs)
        raise RuntimeError("injected failure after command append")

    monkeypatch.setattr(PostgresTransactionalCommandWriter, "append", broken)
    proposal = await DecisionService().decide(context)
    with pytest.raises(RuntimeError):
        await run.jobs.complete(claim, context, proposal)
    assert await count(run, CommandRecord, CommandRecord.request_id == f"proposal:{claim.job_id}") == 0
    monkeypatch.setattr(PostgresTransactionalCommandWriter, "append", original)
    assert await run.jobs.complete(claim, context, proposal)
    assert not await run.jobs.complete(claim, context, proposal)
    assert not await run.jobs.fail(claim, "old_claim")
    assert await count(run, CommandRecord, CommandRecord.request_id == f"proposal:{claim.job_id}") == 1
    async with run.sessions() as session:
        job = await session.get(DecisionJob, claim.job_id)
        assert job.status == "completed" and job.input_context["context"] == context.model_dump(mode="json")
        next_task = await session.scalar(select(DecisionJob).where(
            DecisionJob.run_id == run.run_id, DecisionJob.agent_id == claim.agent_id, DecisionJob.status == "pending",
        ))
        assert next_task.source_event_id == resumed.event_id
    while (other := await run.jobs.claim()) is not None:
        assert other.agent_id != claim.agent_id


async def test_terminal_guard_and_postgres_reconciliation_of_missing_rule_receipts(rule_run):
    run = rule_run
    started = await start(run)
    hub = EventHub()
    observer = RuleDecisionObserver(run.jobs)
    for kind in RULE_EVENTS:
        hub.subscribe(kind, observer)
    assert await reconcile_once(run.sessions, observer.observer_id, hub) == 1
    claim = await run.jobs.claim()
    context = await run.reader.load(claim.run_id, claim.agent_id)
    await run.jobs.record_context(claim, context)
    await control(run, "StopRun")
    assert await reconcile_once(run.sessions, observer.observer_id, hub) == 1
    assert await reconcile_once(run.sessions, observer.observer_id, hub) == 0
    assert not await run.jobs.observe(started)
    assert await count(run, DecisionJob, DecisionJob.status == "cancelled") == 8
    assert not await run.jobs.complete(claim, context, await DecisionService().decide(context))
    assert await count(run, CommandRecord, CommandRecord.type == "ProposeAction") == 0


async def test_third_consecutive_rejection_stops_auto_reevaluation_but_resume_starts_new_root(rule_run):
    run = rule_run
    await run.jobs.observe(await start(run))
    async with run.sessions.begin() as session:
        await session.execute(update(DecisionJob).where(
            DecisionJob.run_id == run.run_id, DecisionJob.agent_id != run.chen,
        ).values(next_attempt_at=datetime.now(timezone.utc) + timedelta(hours=1)))
    for expected in range(3):
        claim = await run.jobs.claim()
        assert claim is not None and claim.agent_id == run.chen
        context = await run.reader.load(claim.run_id, claim.agent_id)
        assert await run.jobs.record_context(claim, context)
        assert await run.jobs.complete(claim, context, await DecisionService().decide(context))
        async with run.sessions.begin() as session:
            job = await session.get(DecisionJob, claim.job_id)
            assert job.input_context["rejection_count"] == expected
            # Simulate a version change in the interval between submission and World execution.
            await session.execute(update(AgentState).where(
                AgentState.run_id == run.run_id, AgentState.agent_id == run.chen,
            ).values(plan_version=AgentState.plan_version + 1))
        result = await run.processor.process_next(run.run_id)
        assert result.status is ProcessStatus.REJECTED
        (rejected,) = await run.reads.events_after(run.run_id, context.context_event_seq, limit=200)
        assert rejected.type is EventType.ACTION_REJECTED and rejected.payload["reason"] == "stale_plan"
        assert await run.jobs.observe(rejected)
    assert await run.jobs.claim() is None
    status = await DecisionReadService(run.sessions).agent_status(run.run_id, run.chen)
    assert status.status == "failed" and status.error_code == "stale_plan"
    await control(run, "PauseRun")
    await run.jobs.observe(await control(run, "ResumeRun"))
    new_root = await run.jobs.claim()
    assert new_root is not None and new_root.agent_id == run.chen
    async with run.sessions() as session:
        job = await session.get(DecisionJob, new_root.job_id)
        assert job.input_context["rejection_count"] == 0
