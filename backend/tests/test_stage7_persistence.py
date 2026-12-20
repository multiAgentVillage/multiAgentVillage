"""Opt-in isolated integration. RUN_STAGE7_SOAK=1 enables extended two-day PG runs."""
import asyncio
from collections import Counter
import os
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.application.command_processor import CommandProcessor, ProcessStatus
from app.application.decision_service import DecisionService
from app.application.replay_service import ReplayService
from app.application.rule_jobs import RuleJobWorker
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.config import Settings
from app.domain.commands import CommandEnvelope, CommandKind
from app.domain.configuration import default_v3_config
from app.domain.events import EventType
from app.infrastructure.postgres.archive import PostgresRunArchiveStore
from app.infrastructure.postgres.budget import PostgresBudgetCoordinator
from app.infrastructure.postgres.experiments import build_experiment_service
from app.infrastructure.postgres.models import (
    AgentProfile, AgentState, DecisionJob, EventRecord, Experiment, Memory, ModelCall, Run, Snapshot,
)
from app.infrastructure.postgres.observations import PostgresObservationStore
from app.infrastructure.postgres.replay import PostgresReplayStore
from app.infrastructure.postgres.repositories import (
    PostgresCommandInbox, PostgresUnitOfWork, RuntimeCommandCodec, event_from_record,
)
from app.infrastructure.postgres.rule_context import PostgresRuleContextReader
from app.infrastructure.postgres.rule_jobs import PostgresRuleJobStore
from app.infrastructure.postgres.runs import build_run_creation_service
from app.infrastructure.postgres.scheduler import PostgresSchedulerSource
from app.infrastructure.postgres.workbench import PostgresWorkbenchQueries
from app.ports.model_gateway import ModelResponse

if os.getenv("RUN_POSTGRES_TESTS") != "1":
    pytest.skip("requires an independent PostgreSQL test database", allow_module_level=True)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def campus(request):
    url = Settings().sqlalchemy_url
    assert "test" in (url.database or "").lower()
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    run_id = "phase1-" + uuid4().hex
    exp = "exp-" + run_id
    factor = getattr(request, "param", None)
    cfg = default_v3_config("tsinghua17" if isinstance(factor, int) else "tsinghua17_hybrid")
    if isinstance(factor, int):
        for act in cfg["activities"]:
            for field in ("starts_at_ms", "ends_at_ms"):
                act[field] = act[field]*60//factor
        cfg["campus_clock"]["time_multiplier"] = factor
    elif factor is None:
        cfg["agents"] = cfg["agents"][:1]
    await build_experiment_service(sessions).create(exp, exp, cfg)
    await build_run_creation_service(sessions).create(run_id, exp)
    processor = CommandProcessor(lambda: PostgresUnitOfWork(sessions), RuntimeCommandCodec(), snapshot_interval=100)
    inbox = PostgresCommandInbox(sessions)

    async def send(kind, payload=None):
        await inbox.append(CommandEnvelope(command_id=uuid4().hex, run_id=run_id,
                                           request_id=uuid4().hex, type=kind, payload=payload or {}))
        result = await processor.process_next(run_id)
        assert result.status == ProcessStatus.APPLIED, result

    await send(CommandKind.VALIDATE_CONFIG)
    await send(CommandKind.START)
    try:
        yield sessions, run_id, processor, send, factor
    finally:
        async with sessions() as session:
            status = (await session.get(Run, run_id)).status
        if status in ("RUNNING", "PAUSED"):
            await send(CommandKind.STOP)
        await PostgresRunArchiveStore(sessions).delete_run(run_id)
        async with sessions.begin() as session:
            await session.execute(delete(AgentProfile).where(AgentProfile.experiment_id == exp))
            await session.execute(delete(Experiment).where(Experiment.experiment_id == exp))
        await engine.dispose()


async def events(sessions, run_id, after=0):
    async with sessions() as session:
        return [event_from_record(r) for r in (await session.scalars(select(EventRecord).where(
            EventRecord.run_id == run_id, EventRecord.seq > after).order_by(EventRecord.seq))).all()]


async def test_planning_sleep_replay_and_quota(campus):
    sessions, rid, processor, send, _ = campus
    budget = PostgresBudgetCoordinator(sessions)
    jobs = PostgresRuleJobStore(sessions, budget=budget)
    ctx = PostgresRuleContextReader(sessions, llm_enabled=True)
    calls = []

    class Fake:
        async def generate(self, request):
            calls.append(request)
            text = ('{"schedule_items":[{"after_minutes":30,"target_location_id":"old-lib-desks"}]}'
                    if request.max_output_tokens == 2048 else
                    '{"action":"WAIT","activity_kind":"sleep","duration_minutes":60,"activity_description":"睡觉"}')
            return ModelResponse(text=text, input_tokens=1, output_tokens=1)

    worker = RuleJobWorker(jobs, ctx, DecisionService(LLMDecisionStrategy(Fake()), budget=budget))
    for e in await events(sessions, rid):
        await jobs.observe(e)
    await asyncio.gather(worker.process_once(), worker.process_once())
    assert [r.max_output_tokens for r in calls] == [2048, 768]
    assert all("早餐 06:30–09:00" in r.prompt and "个人住所" in r.prompt for r in calls)
    async with sessions() as session:
        snapshot = (await session.get(Run, rid)).config_snapshot
        assert snapshot["meal_hours"]["lunch"] == ["11:00", "13:30"]
        versions = (await session.scalars(select(ModelCall.prompt_version).where(ModelCall.run_id == rid))).all()
        assert len(versions) == 2 and all(v.endswith("-routine-1") for v in versions)
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    view = await PostgresWorkbenchQueries(sessions).state(rid)
    assert view.campus_time == "2026-09-07T06:00"
    a, = view.agents
    assert a.is_sleeping and a.expected_wake_at_sim_time_ms == 60000
    await processor.advance_time(rid, 30000)
    await send(CommandKind.PUBLISH_NOTICE, {"content": "missed", "recipient_agent_ids": [a.agent_id]})
    notice = next(e for e in await events(sessions, rid) if e.type == EventType.NOTICE_PUBLISHED)
    assert await jobs.wake_due() == 0
    assert not notice.payload["perceived_agent_ids"]
    await processor.advance_time(rid, 30000)
    source = PostgresSchedulerSource(sessions)
    due, = await source.due_actions(rid)
    await source.enqueue_completion(due)
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    # Deliberately read before deliveries and deliver the sleeping notice after waking.
    fresh = await ctx.load(rid, a.agent_id)
    assert fresh.planning_attempts == 1 and fresh.daily_plan_done and fresh.planning_ready_at == 120000
    assert any("睡觉" in m.content for m in fresh.retrieved_memories)
    assert fresh.next_schedule().at_sim_time_ms == 30000
    assert fresh.missed_until_ms == 60000
    await jobs.observe(notice)
    completed = next(e for e in await events(sessions, rid) if e.type == EventType.ACTION_COMPLETED)
    await asyncio.gather(jobs.observe(completed), jobs.observe(completed))
    async with sessions() as session:
        memories = (await session.scalars(select(Memory).where(Memory.run_id == rid))).all()
        assert not any(m.content == "missed" for m in memories)
        assert len([m for m in memories if "experience" in m.topics]) == 1
        pending = (await session.scalars(select(DecisionJob).where(
            DecisionJob.run_id == rid, DecisionJob.status == "pending"))).all()
        assert len(pending) == 1
    replay = ReplayService.from_source(PostgresReplayStore(sessions))
    early = await replay.agent_at(rid, a.agent_id, at_seq=completed.seq, sim_time_ms=59000)
    assert early.decision_status.source == "model"
    assert early.decision_status.summary == early.last_decision.summary
    assert early.is_sleeping and all("睡觉" not in m.content for m in early.memories)
    late = await replay.agent_at(rid, a.agent_id, at_seq=completed.seq, sim_time_ms=60000)
    assert not late.is_sleeping and len(late.schedule) == 1
    assert len(calls) == 2


@pytest.mark.skipif(os.getenv("RUN_STAGE7_SOAK") != "1", reason="opt-in extended PG soak")
@pytest.mark.parametrize("campus", [60, 120], indirect=True)
async def test_rules_db_two_days(campus):
    sessions, rid, processor, send, factor = campus
    jobs = PostgresRuleJobStore(sessions)
    worker = RuleJobWorker(jobs, PostgresRuleContextReader(sessions), DecisionService())
    source = PostgresSchedulerSource(sessions)
    last = now = 0
    recovered = False
    while now < (2880+21)*60000//factor:
        for action in await source.due_actions(rid):
            await source.enqueue_completion(action)
            assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
        for event in await events(sessions, rid, last):
            last = event.seq
            await jobs.observe(event)
        while await worker.process_once():
            while (res := await processor.process_next(rid)).status != ProcessStatus.IDLE:
                assert res.status == ProcessStatus.APPLIED, res
        async with sessions() as session:
            actors = (await session.scalars(select(AgentState).where(AgentState.run_id == rid))).all()
        assert len(actors) == 17 and all(a.action_id for a in actors)
        if not recovered and all(a.action_payload.get("activity_kind") == "sleep" for a in actors):
            await processor.recover_run(rid)
            await send(CommandKind.RESUME)
            recovered = True
        step = min(a.action_ends_at_ms for a in actors) - now
        assert step > 0
        await processor.advance_time(rid, step)
        now += step
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ModelCall).where(ModelCall.run_id == rid)) == 0
        rows = (await session.scalars(select(Memory).where(Memory.run_id == rid))).all()
        assert await session.scalar(select(func.count()).select_from(Snapshot).where(Snapshot.run_id == rid)) > 0
    assert recovered
    for a in actors:
        kinds = Counter(m.topics[1] for m in rows if m.agent_id == a.agent_id and "experience" in m.topics)
        assert kinds["meal"] == 6 and kinds["sleep"] == 2 and kinds["wash"] >= 4, (a.agent_id, kinds)
    replay = ReplayService.from_source(PostgresReplayStore(sessions))
    snap = await replay.view_at(rid, sim_time_ms=now)
    assert snap.snapshot_seq_used
    class NoSnapshots(PostgresReplayStore):
        async def load_nearest_snapshot(self, run_id, seq):
            return None
    full = await ReplayService.from_source(NoSnapshots(sessions)).view_at(rid, sim_time_ms=now)
    live = await PostgresWorkbenchQueries(sessions).state(rid)
    assert snap.state.agents == full.state.agents == live.agents
    print(f"factor={factor} actors=17 seq={live.last_seq} memories={len(rows)} sim_ms={now}")


async def test_empty_plan_quota_cooldown_and_restart(campus):
    sessions, rid, processor, _, _ = campus
    calls = []

    class Fake:
        async def generate(self, request):
            calls.append(request.max_output_tokens)
            text = ('{"schedule_items":[]}' if request.max_output_tokens == 2048 else
                    '{"action":"WAIT","activity_kind":"study","duration_minutes":120}')
            return ModelResponse(text=text, input_tokens=1, output_tokens=1)

    last = 0
    for step in range(5):
        budget = PostgresBudgetCoordinator(sessions)
        jobs = PostgresRuleJobStore(sessions, budget=budget)
        ctx = PostgresRuleContextReader(sessions, llm_enabled=True)
        worker = RuleJobWorker(jobs, ctx, DecisionService(LLMDecisionStrategy(Fake()), budget=budget))
        for e in await events(sessions, rid, last):
            last = e.seq
            await jobs.observe(e)
        await asyncio.gather(worker.process_once(), worker.process_once())
        assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
        assert calls.count(2048) == min(4, step+1) and calls.count(768) == step+1
        await processor.advance_time(rid, 120000)
        source = PostgresSchedulerSource(sessions)
        due, = await source.due_actions(rid)
        await source.enqueue_completion(due)
        assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED

    async with sessions() as session:
        jobs = (await session.scalars(select(DecisionJob).where(DecisionJob.run_id == rid))).all()
        plans = [m for job in jobs for m in job.input_context["campus_calls"].values() if m["plan"]]
        assert len(plans) == 4 and all(m["items"] == 0 for m in plans)
        assert (await session.get(Run, rid)).model_requests_reserved == 0


@pytest.mark.skipif(os.getenv("RUN_STAGE7_SOAK") != "1", reason="opt-in 17 actor hybrid soak")
@pytest.mark.parametrize("campus", ["hybrid"], indirect=True)
async def test_fake_day_hybrid_merged_deadlines(campus):
    """One simulated day, clocked at action boundaries. All 17 actors hit a schedule and finish together."""
    sessions, rid, processor, _, _ = campus
    budget = PostgresBudgetCoordinator(sessions)
    jobs = PostgresRuleJobStore(sessions, budget=budget)
    counts = Counter()

    class Fake:
        async def generate(self, request):
            counts[request.max_output_tokens] += 1
            if request.max_output_tokens == 2048:
                text = '{"schedule_items":[{"after_minutes":360,"target_location_id":"old-lib-desks"}]}'
            else:
                current = request.prompt.split("【当前时空】", 1)[1].split("【", 1)[0].strip()
                assert current.startswith("2026-09-")
                sleep = "T00:00 " in current
                kind = "sleep" if sleep else "study"
                text = '{"action":"WAIT","duration_minutes":360,"activity_kind":"' + kind + '"}'
            return ModelResponse(text=text, input_tokens=2, output_tokens=1)

    source = PostgresSchedulerSource(sessions)
    last = 0
    for tick in range(5):
        if tick:
            await processor.advance_time(rid, 360000)
            due = await source.due_actions(rid)
            assert len(due) == 17
            assert not await jobs.wake_due()
            for action in due:
                await source.enqueue_completion(action)
                assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
        for event in await events(sessions, rid, last):
            last = event.seq
            await jobs.observe(event)
        worker = RuleJobWorker(jobs, PostgresRuleContextReader(sessions, llm_enabled=True),
                               DecisionService(LLMDecisionStrategy(Fake()), budget=budget))
        assert sum(await asyncio.gather(worker.process_once(), worker.process_once())) == 17
        while (res := await processor.process_next(rid)).status != ProcessStatus.IDLE:
            assert res.status == ProcessStatus.APPLIED
        assert counts[768] == 17*(tick+1)
        assert counts[2048] == 17*(tick+1)
        live = await PostgresWorkbenchQueries(sessions).state(rid)
        assert all(a.is_sleeping == (tick == 3) for a in live.agents)
    assert live.campus_time == "2026-09-08T06:00"
    replay = ReplayService.from_source(PostgresReplayStore(sessions))
    before = await replay.view_at(rid, sim_time_ms=1439999)
    assert all(a.is_sleeping for a in before.state.agents)
    after = await replay.view_at(rid, sim_time_ms=1440000)
    assert after.state.agents == live.agents
    assert sum(counts.values()) == 170


async def test_plan_reservation_ownership_and_renewal(campus):
    from dataclasses import replace

    sessions, rid, _, _, _ = campus
    budget = PostgresBudgetCoordinator(sessions)
    jobs = PostgresRuleJobStore(sessions, budget=budget)
    for event in await events(sessions, rid):
        await jobs.observe(event)
    claim = await jobs.claim()
    ctx = await PostgresRuleContextReader(sessions, llm_enabled=True).load(rid, claim.agent_id)
    assert await jobs.record_context(claim, ctx)
    assert not await jobs.renew(replace(claim, attempt=claim.attempt+1))
    assert await jobs.renew(claim)

    async def reserve(token):
        return await budget.reserve(rid, claim.job_id, attempt=1, provider="fixture", model_name="fixture",
                                    prompt_version="plan", min_remaining=2,
                                    campus_request=(ctx, (token, claim.attempt), True))

    assert await reserve("obsolete") is None
    calls = await asyncio.gather(reserve(claim.token), reserve(claim.token))
    call, = [c for c in calls if c]
    await budget.settle(call, rid, request_status="timed_out", latency_ms=20000,
                        input_tokens=None, output_tokens=None)
    fresh = await PostgresRuleContextReader(sessions, llm_enabled=True).load(rid, claim.agent_id)
    assert fresh.planning_attempts == 1 and fresh.planning_ready_at == 30000
    assert not fresh.daily_plan_done and not fresh.consecutive_failures


@pytest.mark.skipif(os.getenv("RUN_STAGE7_SOAK") != "1", reason="opt-in concurrent budget soak")
async def test_run_budget_2000_concurrent_reservations_without_provider(campus):
    sessions, rid, _, _, _ = campus
    budget = PostgresBudgetCoordinator(sessions)
    jobs = PostgresRuleJobStore(sessions, budget=budget)
    for event in await events(sessions, rid):
        await jobs.observe(event)
    claim = await jobs.claim()
    reserved = []
    for _ in range(401):
        batch = await asyncio.gather(*(budget.reserve(
            rid, claim.job_id, attempt=1, provider="fixture", model_name="fixture", prompt_version="test",
        ) for _ in range(5)))
        reserved.extend(c for c in batch if c)
    assert len(set(reserved)) == len(reserved) == 2000
    async with sessions() as session:
        row = await session.get(Run, rid)
        assert row.model_requests_reserved == 2000 and row.model_requests_used == 0
