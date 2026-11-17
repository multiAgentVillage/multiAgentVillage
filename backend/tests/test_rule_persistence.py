"""Real-PostgreSQL tests for the rule observer, job leases and wake/read paths.

Opt in with RUN_POSTGRES_TESTS=1 and a migrated database whose name contains
'test'. Sessions share an outer transaction which is always rolled back.
"""
from datetime import datetime, timedelta, timezone
import os
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.cognition.observers import RuleObserver
from app.domain.decisions import DecisionContext
from app.domain.events import DomainEvent, EventType
from app.infrastructure.postgres.decision_read import PostgresDecisionReadQueries
from app.infrastructure.postgres.models import (
    AgentState, CommandRecord, ConsumerReceipt, DecisionJob, EventRecord, Experiment, Run,
)
from app.infrastructure.postgres.rule_jobs import (
    PostgresDecisionJobStore, PostgresRuleObservationStore, PostgresWakeStore,
)
from app.infrastructure.redis.transport import EventHub, reconcile_once
from app.ports.jobs import StaleClaimError

AGENTS = [f"agent-{index}" for index in range(8)]


def run_event(
    run_id: str, kind: EventType, *, seq: int, event_id: str,
    causation_id: str = "cmd-1", correlation_id: str = "req-1", payload: dict | None = None,
    sim_time_ms: int = 0,
) -> dict:
    event = DomainEvent.model_validate({
        "event_id": event_id, "run_id": run_id, "seq": seq, "type": kind.value,
        "schema_version": 1, "sim_time_ms": sim_time_ms,
        "occurred_at": "2026-11-17T00:00:00Z",
        "correlation_id": correlation_id, "causation_id": causation_id,
        "payload": payload if payload is not None else {},
    })
    values = event.model_dump(mode="json")
    values["occurred_at"] = event.occurred_at
    values["type"] = event.type.value
    return values


async def seed_run(
    conn, *, run_id: str, status: str = "RUNNING", schema_version: int = 2,
    sim_time_ms: int = 0, run_epoch: int = 0, plans: dict[str, dict] | None = None,
) -> str:
    experiment_id = f"exp-{uuid4().hex[:12]}"
    await conn.execute(insert(Experiment), {"experiment_id": experiment_id, "name": "test"})
    config = {
        "schema_version": schema_version, "name": run_id,
        "agents": [{"agent_id": agent, "name": agent} for agent in AGENTS],
    }
    await conn.execute(insert(Run), {
        "run_id": run_id, "experiment_id": experiment_id, "status": status,
        "sim_time_ms": sim_time_ms, "run_epoch": run_epoch, "config_snapshot": config,
    })
    for agent in AGENTS:
        await conn.execute(insert(AgentState), {
            "run_id": run_id, "agent_id": agent,
            "plan": (plans or {}).get(agent, {}),
        })
    return experiment_id


@pytest_asyncio.fixture
async def pg():
    if os.getenv("RUN_POSTGRES_TESTS") != "1":
        pytest.skip("explicit RUN_POSTGRES_TESTS=1 required")
    url = Settings().sqlalchemy_url
    if not url.database or "test" not in url.database.lower():
        pytest.fail("requires a migrated independent database with 'test' in its name")
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            outer = await conn.begin()
            try:
                sessions = async_sessionmaker(
                    conn, expire_on_commit=False, join_transaction_mode="create_savepoint",
                )
                yield conn, sessions
            finally:
                await outer.rollback()
    finally:
        await engine.dispose()


async def observe(sessions, event_dict: dict) -> object:
    event = DomainEvent.model_validate({**event_dict, "occurred_at": event_dict["occurred_at"].isoformat()})
    return await PostgresRuleObservationStore(sessions).observe(event)


async def decision_jobs(sessions, **where):
    """Fetch ORM entities through a session: raw connections return plain tuples."""
    async with sessions() as session:
        statement = select(DecisionJob)
        for key, value in where.items():
            statement = statement.where(getattr(DecisionJob, key) == value)
        return (await session.scalars(statement)).all()


async def start_run(sessions, conn, *, run_id: str = "rule-run", **kwargs) -> str:
    await seed_run(conn, run_id=run_id, **kwargs)
    event_dict = run_event(
        run_id, EventType.RUN_STARTED, seq=1, event_id=f"evt-start-{uuid4().hex[:8]}",
        payload={"status": "RUNNING", "run_epoch": 0, "reason": "manual"},
    )
    values = dict(event_dict)
    values["occurred_at"] = event_dict["occurred_at"]
    await conn.execute(insert(EventRecord), values)
    effects = await observe(sessions, event_dict)  # the first tasks come from RunStarted
    return event_dict["event_id"], effects


async def test_run_started_creates_eight_root_tasks_and_redelivery_is_duplicate(pg):
    conn, sessions = pg
    event_id, first = await start_run(sessions, conn)
    event_dict = run_event(
        "rule-run", EventType.RUN_STARTED, seq=1, event_id=event_id,
        payload={"status": "RUNNING", "run_epoch": 0, "reason": "manual"},
    )
    second = await observe(sessions, event_dict)
    assert (first.created, first.claimed) == (8, True)
    assert (second.created, second.claimed) == (0, False)
    jobs = await decision_jobs(sessions, run_id="rule-run")
    assert len(jobs) == 8
    assert {job.status for job in jobs} == {"pending"}
    assert all(job.task_key.startswith("event:") for job in jobs)
    assert all(job.input_context["rejection_count"] == 0 for job in jobs)
    assert await conn.scalar(select(func.count()).select_from(ConsumerReceipt).where(
        ConsumerReceipt.consumer_name == "rule-decisions-v1", ConsumerReceipt.event_id == event_id,
    )) == 1


async def test_stimulus_merges_into_unfinished_job_without_overwriting_context(pg):
    conn, sessions = pg
    await start_run(sessions, conn)
    arrived = run_event(
        "rule-run", EventType.AGENT_ARRIVED, seq=2, event_id="evt-arrived",
        payload={"agent_id": "agent-0", "action_id": "act-1", "location_id": "library", "schedule_id": "s-1"},
    )
    await conn.execute(insert(EventRecord), arrived)
    effects = await observe(sessions, arrived)
    assert (effects.merged, effects.created) == (1, 0)
    (job,) = await decision_jobs(sessions, run_id="rule-run", agent_id="agent-0")
    assert job.needs_reevaluation is True
    assert job.input_context["pending_stimulus"]["event_id"] == "evt-arrived"
    assert job.input_context["pending_stimulus"]["event_seq"] == 2
    assert await conn.scalar(select(func.count()).select_from(DecisionJob).where(
        DecisionJob.run_id == "rule-run",
    )) == 8


async def test_run_stopped_cancels_unfinished_tasks_even_in_terminal_state(pg):
    conn, sessions = pg
    await start_run(sessions, conn)
    await conn.execute(update(Run).where(Run.run_id == "rule-run").values(status="FINISHED", run_epoch=1))
    stopped = run_event(
        "rule-run", EventType.RUN_STOPPED, seq=2, event_id="evt-stopped",
        payload={"status": "FINISHED", "run_epoch": 1, "reason": "manual"},
    )
    await conn.execute(insert(EventRecord), stopped)
    effects = await observe(sessions, stopped)
    assert effects.cancelled == 8 and effects.claimed is True
    jobs = await decision_jobs(sessions, run_id="rule-run")
    statuses = [job.status for job in jobs]
    assert set(statuses) == {"cancelled"}


async def test_schema1_and_terminal_and_stale_epoch_receipt_only(pg):
    conn, sessions = pg
    await seed_run(conn, run_id="old-run", schema_version=1)
    old = run_event(
        "old-run", EventType.RUN_STARTED, seq=1, event_id="evt-old",
        payload={"status": "RUNNING", "run_epoch": 0, "reason": "manual"},
    )
    await conn.execute(insert(EventRecord), old)
    assert (await observe(sessions, old)).created == 0

    await seed_run(conn, run_id="done-run", status="FINISHED")
    done = run_event(
        "done-run", EventType.AGENT_ARRIVED, seq=1, event_id="evt-done",
        payload={"agent_id": "agent-0"},
    )
    await conn.execute(insert(EventRecord), done)
    assert (await observe(sessions, done)).created == 0

    await start_run(sessions, conn, run_id="epoch-run")
    stale = run_event(
        "epoch-run", EventType.RUN_RESUMED, seq=2, event_id="evt-stale",
        payload={"status": "RUNNING", "run_epoch": 7, "reason": "resume"},
    )
    await conn.execute(insert(EventRecord), stale)
    effects = await observe(sessions, stale)
    assert effects.created == 0 and effects.claimed is True


async def test_action_rejected_derives_with_count_and_stops_after_third(pg):
    conn, sessions = pg
    await start_run(sessions, conn)
    parent_id = (await conn.execute(select(DecisionJob.job_id).where(
        DecisionJob.run_id == "rule-run", DecisionJob.agent_id == "agent-0",
    ))).scalars().one()
    await conn.execute(update(DecisionJob).where(DecisionJob.job_id == parent_id).values(
        status="completed",
        result={"proposal": {"action": "MOVE", "target": "library", "source": "rule", "summary": "x"},
                "proposal_command_id": "cmd-p", "next_evaluation_at_sim_time_ms": 5000},
        input_context={"context": None, "rejection_count": 0, "schedule_id": "s-1", "pending_stimulus": None},
    ))
    await conn.execute(insert(CommandRecord), {
        "command_id": "cmd-p", "request_id": "proposal:whatever", "run_id": "rule-run",
        "type": "ProposeAction", "payload": {}, "status": "rejected",
        "correlation_id": "req-1", "rejection_reason": "stale_plan",
    })
    derived_ids: set[str] = set()
    proposal_command_id = "cmd-p"
    for index in range(3):
        rejected = run_event(
            "rule-run", EventType.ACTION_REJECTED, seq=3 + index,
            event_id=f"evt-rej-{index}", causation_id=proposal_command_id,
            payload={"agent_id": "agent-0", "reason": "stale_plan", "schedule_id": "s-1"},
        )
        await conn.execute(insert(EventRecord), rejected)
        effects = await observe(sessions, rejected)
        rows = await decision_jobs(sessions, run_id="rule-run", agent_id="agent-0")
        rows.sort(key=lambda job: job.job_id)
        new = [row for row in rows if row.job_id not in derived_ids and row.job_id != parent_id]
        if index < 2:
            assert effects.created == 1 and len(new) == 1
            derived = new[0]
            derived_ids.add(derived.job_id)
            assert derived.input_context["rejection_count"] == index + 1
            assert derived.input_context["schedule_id"] == "s-1"
            # The derived task runs and its own proposal is rejected next.
            proposal_command_id = f"cmd-p{index + 1}"
            await conn.execute(update(DecisionJob).where(DecisionJob.job_id == derived.job_id).values(
                status="completed",
                result={"proposal": {}, "proposal_command_id": proposal_command_id},
            ))
            await conn.execute(insert(CommandRecord), {
                "command_id": proposal_command_id, "request_id": f"proposal:{derived.job_id}",
                "run_id": "rule-run", "type": "ProposeAction", "payload": {},
                "status": "rejected", "correlation_id": "req-1", "rejection_reason": "stale_plan",
            })
        else:
            # Third consecutive rejection stops automatic re-evaluation.
            assert effects.created == 0 and new == []
    assert len(derived_ids) == 2


async def test_actor_busy_defers_and_invalid_reasons_never_reevaluate(pg):
    conn, sessions = pg
    await start_run(sessions, conn)
    for index, reason in enumerate(("actor_busy", "invalid_schedule", "no_route", "invalid_action")):
        rejected = run_event(
            "rule-run", EventType.ACTION_REJECTED, seq=2 + index, event_id=f"evt-{reason}",
            causation_id="cmd-none", payload={"agent_id": "agent-0", "reason": reason, "schedule_id": "s-1"},
        )
        await conn.execute(insert(EventRecord), rejected)
        assert (await observe(sessions, rejected)).created == 0
    assert await conn.scalar(select(func.count()).select_from(DecisionJob).where(
        DecisionJob.run_id == "rule-run",
    )) == 8


async def test_stale_epoch_rejection_cancels_unfinished(pg):
    conn, sessions = pg
    await start_run(sessions, conn)
    rejected = run_event(
        "rule-run", EventType.ACTION_REJECTED, seq=2, event_id="evt-epoch",
        payload={"agent_id": "agent-0", "reason": "stale_epoch", "schedule_id": "s-1"},
    )
    await conn.execute(insert(EventRecord), rejected)
    effects = await observe(sessions, rejected)
    assert effects.cancelled == 8


async def test_paused_run_jobs_are_not_claimed(pg):
    conn, sessions = pg
    await start_run(sessions, conn)
    await conn.execute(update(Run).where(Run.run_id == "rule-run").values(status="PAUSED"))
    claimed = await PostgresDecisionJobStore(sessions).claim(
        20, lease_seconds=15.0, now=datetime.now(timezone.utc),
    )
    assert claimed == ()
    # Resume makes the same pending tasks claimable again.
    await conn.execute(update(Run).where(Run.run_id == "rule-run").values(status="RUNNING"))
    claimed = await PostgresDecisionJobStore(sessions).claim(
        20, lease_seconds=15.0, now=datetime.now(timezone.utc),
    )
    assert len(claimed) == 8


async def test_claim_lease_expiry_and_stale_commit_protection(pg):
    conn, sessions = pg
    await start_run(sessions, conn)
    store = PostgresDecisionJobStore(sessions)
    now = datetime.now(timezone.utc)
    claimed = await store.claim(20, lease_seconds=15.0, now=now)
    assert len(claimed) == 8
    assert all(job.attempts == 1 and job.claim_token for job in claimed)
    assert not await store.claim(20, lease_seconds=15.0, now=now)  # lease still active
    first = claimed[0]
    await conn.execute(update(DecisionJob).where(
        DecisionJob.job_id == first.job_id,
    ).values(lease_expires_at=datetime(2020, 1, 1, tzinfo=timezone.utc)))
    (reclaimed,) = await store.claim(20, lease_seconds=15.0, now=now)
    assert reclaimed.job_id == first.job_id and reclaimed.attempts == 2
    assert reclaimed.claim_token != first.claim_token
    async with sessions.begin() as session:
        with pytest.raises(StaleClaimError):
            await store.complete(
                first.job_id, first.claim_token, first.attempts,
                {"proposal": {}, "proposal_command_id": "cmd-x"}, session=session,
            )
    async with sessions.begin() as session:
        await store.complete(
            reclaimed.job_id, reclaimed.claim_token, reclaimed.attempts,
            {"proposal": {}, "proposal_command_id": "cmd-y"}, session=session,
        )
    (job,) = await decision_jobs(sessions, job_id=first.job_id)
    assert job.status == "completed" and job.result["proposal_command_id"] == "cmd-y"


async def test_claim_skips_role_with_unprocessed_previous_proposal(pg):
    conn, sessions = pg
    await start_run(sessions, conn)
    job_id = (await conn.execute(select(DecisionJob.job_id).where(
        DecisionJob.run_id == "rule-run", DecisionJob.agent_id == "agent-0",
    ))).scalars().one()
    await conn.execute(update(DecisionJob).where(DecisionJob.job_id == job_id).values(
        status="completed", result={"proposal": {}, "proposal_command_id": "cmd-waiting"},
    ))
    await conn.execute(insert(CommandRecord), {
        "command_id": "cmd-waiting", "request_id": "proposal:waiting", "run_id": "rule-run",
        "type": "ProposeAction", "payload": {}, "status": "pending", "correlation_id": "req-1",
    })
    arrived = run_event(
        "rule-run", EventType.AGENT_ARRIVED, seq=2, event_id="evt-arrive-2",
        payload={"agent_id": "agent-0"},
    )
    await conn.execute(insert(EventRecord), arrived)
    await observe(sessions, arrived)  # creates the next task for agent-0
    claimed = await PostgresDecisionJobStore(sessions).claim(
        20, lease_seconds=15.0, now=datetime.now(timezone.utc),
    )
    assert {job.agent_id for job in claimed} == set(AGENTS) - {"agent-0"}


async def test_result_and_command_share_transaction_with_rollback(pg):
    conn, sessions = pg
    await start_run(sessions, conn)
    store = PostgresDecisionJobStore(sessions)
    (job,) = await store.claim(1, lease_seconds=15.0, now=datetime.now(timezone.utc))
    with pytest.raises(StaleClaimError):
        async with sessions.begin() as session:
            await session.execute(insert(CommandRecord), {
                "command_id": "cmd-atomic", "request_id": f"proposal:{job.job_id}",
                "run_id": "rule-run", "type": "ProposeAction", "payload": {},
                "correlation_id": "req-1",
            })
            await store.complete(
                job.job_id, "wrong-token", job.attempts,
                {"proposal": {}, "proposal_command_id": "cmd-atomic"}, session=session,
            )
    assert await conn.scalar(select(func.count()).select_from(CommandRecord).where(
        CommandRecord.command_id == "cmd-atomic",
    )) == 0
    (job,) = await decision_jobs(sessions, job_id=job.job_id)
    assert job.status == "running"


async def test_complete_spawns_next_task_only_from_unprocessed_stimulus(pg):
    conn, sessions = pg
    await start_run(sessions, conn)
    stimulus_event = run_event(
        "rule-run", EventType.AGENT_ARRIVED, seq=2, event_id="evt-stim",
        payload={"agent_id": "agent-0"},
    )
    await conn.execute(insert(EventRecord), stimulus_event)
    store = PostgresDecisionJobStore(sessions)
    (job,) = await store.claim(1, lease_seconds=15.0, now=datetime.now(timezone.utc))
    await conn.execute(update(DecisionJob).where(DecisionJob.job_id == job.job_id).values(
        needs_reevaluation=True,
        input_context={"context": None, "rejection_count": 0, "schedule_id": None,
                       "pending_stimulus": {"event_id": "evt-stim", "event_seq": 2, "correlation_id": "req-1"}},
    ))
    async with sessions.begin() as session:
        await store.complete(
            job.job_id, job.claim_token, job.attempts,
            {"proposal": {}, "proposal_command_id": "cmd-z"}, session=session,
        )
    (successor,) = await decision_jobs(
        sessions, run_id="rule-run", agent_id=job.agent_id, status="pending",
    )
    assert successor.source_event_id == "evt-stim"
    assert successor.input_context["rejection_count"] == 0
    assert successor.input_context["pending_stimulus"] is None


async def test_wake_query_create_and_guards(pg):
    conn, sessions = pg
    plans = {"agent-0": {"next_evaluation_at_sim_time_ms": 5000, "last_proposal_command_id": "cmd-w"}}
    await seed_run(conn, run_id="wake-run", sim_time_ms=5000, plans=plans)
    decision = run_event(
        "wake-run", EventType.DECISION_RECORDED, seq=1, event_id="evt-decision", causation_id="cmd-w",
        payload={"agent_id": "agent-0", "source": "rule", "action": "WAIT", "target": None,
                 "summary": "未到", "memory_refs": [], "schedule_id": "s-1",
                 "next_evaluation_at_sim_time_ms": 5000},
    )
    await conn.execute(insert(EventRecord), decision)
    wake_store = PostgresWakeStore(sessions)
    store = PostgresDecisionJobStore(sessions)
    (target,) = await wake_store.query_due()
    assert target.agent_id == "agent-0" and target.source_event_id == "evt-decision"
    key = f"wake:{target.run_id}:{target.run_epoch}:{target.agent_id}:{target.agent_plan_version}:{target.due_sim_time_ms}"
    assert await store.create_wake(target, key, now=datetime.now(timezone.utc)) is True
    assert await store.create_wake(target, key, now=datetime.now(timezone.utc)) is False
    (created,) = await decision_jobs(sessions, task_key=key)
    assert created.source_event_id == "evt-decision" and created.status == "pending"

    # Paused runs and roles with an action never wake.
    await seed_run(conn, run_id="paused-run", status="PAUSED", sim_time_ms=5000, plans=plans)
    assert all(target.run_id != "paused-run" for target in await wake_store.query_due())
    await conn.execute(update(AgentState).where(
        AgentState.run_id == "wake-run", AgentState.agent_id == "agent-0",
    ).values(action_id="act-1"))
    assert await wake_store.query_due() == ()

    # A target captured before an epoch bump can no longer create a task.
    await conn.execute(update(AgentState).where(
        AgentState.run_id == "wake-run", AgentState.agent_id == "agent-0",
    ).values(action_id=None))
    (stale,) = await wake_store.query_due()
    await conn.execute(update(Run).where(Run.run_id == "wake-run").values(run_epoch=9))
    assert await store.create_wake(stale, key + "-x", now=datetime.now(timezone.utc)) is False


async def test_decision_read_agent_and_run_status(pg):
    conn, sessions = pg
    await seed_run(conn, run_id="read-run")
    await conn.execute(insert(EventRecord), run_event(
        "read-run", EventType.RUN_STARTED, seq=1, event_id="x",
        payload={"status": "RUNNING", "run_epoch": 0, "reason": "manual"},
    ))
    reads = PostgresDecisionReadQueries(sessions)
    from app.application.decision_read import DecisionReadService
    service = DecisionReadService(reads)
    status = await service.agent_status("read-run", "agent-0")
    assert status.status == "idle" and status.source == "rule"
    run_status = await service.run_status("read-run")
    assert run_status.status == "ok" and run_status.failed_jobs == 0

    await conn.execute(insert(DecisionJob), {
        "job_id": "job-pending", "task_key": "event:pending", "run_id": "read-run",
        "agent_id": "agent-0", "source_event_id": "x", "status": "pending", "run_epoch": 0,
        "agent_plan_version": 0, "context_event_seq": 0,
        "input_context": {"rejection_count": 0},
    })
    assert (await service.agent_status("read-run", "agent-0")).status == "pending"

    await conn.execute(update(DecisionJob).where(DecisionJob.job_id == "job-pending").values(
        status="completed", result={"proposal": {"action": "MOVE", "target": "library",
                                                  "source": "rule", "summary": "按日程前往"},
                                    "proposal_command_id": "cmd-applied"},
    ))
    await conn.execute(insert(CommandRecord), {
        "command_id": "cmd-applied", "request_id": "proposal:job-pending", "run_id": "read-run",
        "type": "ProposeAction", "payload": {}, "status": "applied", "correlation_id": "req-1",
    })
    applied = await service.agent_status("read-run", "agent-0")
    assert applied.status == "idle" and applied.summary == "按日程前往"

    await conn.execute(update(CommandRecord).where(
        CommandRecord.command_id == "cmd-applied",
    ).values(status="rejected", rejection_reason="proposal_expired"))
    rejected = await service.agent_status("read-run", "agent-0")
    assert rejected.status == "failed" and rejected.error_code == "proposal_expired"

    await conn.execute(insert(DecisionJob), {
        "job_id": "job-failed", "task_key": "event:failed", "run_id": "read-run",
        "agent_id": "agent-1", "source_event_id": "x", "status": "failed", "run_epoch": 0,
        "agent_plan_version": 0, "context_event_seq": 0, "error_code": "execution_failed",
        "input_context": {"rejection_count": 0},
    })
    degraded = await service.run_status("read-run")
    assert degraded.status == "degraded" and degraded.failed_jobs == 1


async def test_retry_maintenance_command_conditions(pg):
    conn, sessions = pg
    await seed_run(conn, run_id="maint-run")
    await conn.execute(insert(EventRecord), run_event(
        "maint-run", EventType.RUN_STARTED, seq=1, event_id="evt-maint",
        payload={"status": "RUNNING", "run_epoch": 0, "reason": "manual"},
    ))
    store = PostgresDecisionJobStore(sessions)
    failed = {
        "job_id": "job-maint", "task_key": "event:maint", "run_id": "maint-run",
        "agent_id": "agent-0", "source_event_id": "evt-maint", "status": "failed",
        "run_epoch": 0, "agent_plan_version": 0, "context_event_seq": 1,
        "input_context": {"rejection_count": 0}, "error_code": "execution_failed",
    }
    await conn.execute(insert(DecisionJob), failed)
    outcome = await store.reset_failed("job-maint")
    assert outcome.allowed is True
    (job,) = await decision_jobs(sessions, job_id="job-maint")
    assert job.status == "pending" and job.attempts == 0 and job.error_code is None

    await conn.execute(update(DecisionJob).where(
        DecisionJob.job_id == "job-maint",
    ).values(status="failed", attempts=3, error_code="execution_failed"))
    await conn.execute(insert(DecisionJob), {
        **failed, "job_id": "job-sibling", "task_key": "event:sib", "status": "pending",
    })
    refused = await store.reset_failed("job-maint")
    assert refused.allowed is False and "未完成" in refused.reason
    await conn.execute(update(DecisionJob).where(DecisionJob.job_id == "job-sibling").values(status="cancelled"))

    await conn.execute(update(DecisionJob).where(DecisionJob.job_id == "job-maint").values(
        result={"proposal": {}, "proposal_command_id": "cmd-maint"},
    ))
    await conn.execute(insert(CommandRecord), {
        "command_id": "cmd-maint", "request_id": "proposal:job-maint", "run_id": "maint-run",
        "type": "ProposeAction", "payload": {}, "status": "pending", "correlation_id": "req-1",
    })
    refused = await store.reset_failed("job-maint")
    assert refused.allowed is False and "提案" in refused.reason
    await conn.execute(update(DecisionJob).where(DecisionJob.job_id == "job-maint").values(result=None))

    await conn.execute(update(DecisionJob).where(DecisionJob.job_id == "job-maint").values(run_epoch=9))
    refused = await store.reset_failed("job-maint")
    assert refused.allowed is False and "epoch" in refused.reason
    await conn.execute(update(DecisionJob).where(DecisionJob.job_id == "job-maint").values(run_epoch=0))

    await conn.execute(update(Run).where(Run.run_id == "maint-run").values(status="FINISHED"))
    refused = await store.reset_failed("job-maint")
    assert refused.allowed is False and "终态" in refused.reason

    await conn.execute(update(DecisionJob).where(DecisionJob.job_id == "job-maint").values(status="completed"))
    refused = await store.reset_failed("job-maint")
    assert refused.allowed is False and "failed" in refused.reason


async def test_reconcile_repairs_rule_receipts_and_respects_event_scope(pg):
    conn, sessions = pg
    await seed_run(conn, run_id="recon-run")
    values = run_event(
        "recon-run", EventType.RUN_STARTED, seq=1, event_id="evt-recon",
        payload={"status": "RUNNING", "run_epoch": 0, "reason": "manual"},
    )
    await conn.execute(insert(EventRecord), values)
    hub = EventHub()
    hub.subscribe(EventType.RUN_STARTED, RuleObserver(PostgresRuleObservationStore(sessions)))
    assert await reconcile_once(
        sessions, "rule-decisions-v1", hub,
        event_types=tuple(kind.value for kind in RuleObserver.RULE_EVENT_TYPES),
    ) == 1
    assert await reconcile_once(
        sessions, "rule-decisions-v1", hub,
        event_types=tuple(kind.value for kind in RuleObserver.RULE_EVENT_TYPES),
    ) == 0
    assert await conn.scalar(select(func.count()).select_from(DecisionJob).where(
        DecisionJob.run_id == "recon-run",
    )) == 8
    # Out-of-scope event types are never scanned for this consumer.
    assert await reconcile_once(sessions, "rule-decisions-v1", hub, event_types=("NoticePublished",)) == 0
