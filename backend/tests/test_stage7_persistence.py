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
    # Keep this regression suite on the original Stage 7 snapshot.
    if factor not in ("cognitive", "cognitive_pair", "cognitive_budget", "cognitive_public", "cognitive60", "cognitive120", "probe_new"):
        cfg.pop("cognition", None)
    if isinstance(factor, int):
        for act in cfg["activities"]:
            for field in ("starts_at_ms", "ends_at_ms"):
                act[field] = act[field]*60//factor
        cfg["campus_clock"]["time_multiplier"] = factor
    elif factor == "overlap":
        locations = {"shen-zhixing": "auditorium-stage", "lu-mingyuan": "auditorium-stage",
                     "chen-yu": "auditorium-seats"}
        cfg["agents"] = [dict(a, initial_location_id=locations[a["agent_id"]], relationships={})
                         for a in cfg["agents"] if a["agent_id"] in locations]
        cfg["activities"] = [
            dict(cfg["activities"][0], activity_id=aid, host_agent_id=host, starts_at_ms=1000, ends_at_ms=91000)
            for aid, host in (("first", "shen-zhixing"), ("second", "lu-mingyuan"))
        ]
    elif factor in ("probe_old", "probe_new"):
        cfg["agents"] = [dict(a, initial_location_id="auditorium-stage" if a["agent_id"] == "shen-zhixing"
                              else "auditorium-hearth", relationships={}, initial_memories=[])
                         for a in cfg["agents"] if a["agent_id"] in ("li-mu", "chen-yu", "shen-zhixing")]
        cfg["activities"] = [dict(cfg["activities"][0], starts_at_ms=1000, ends_at_ms=61000)]
        cfg["budget"].update(max_model_requests=8, max_output_tokens_per_call=768)
        if os.getenv("STAGE10A_BLIND") == "1":
            names = {"li-mu": "孟舟", "chen-yu": "方禾", "shen-zhixing": "黎远"}
            for a in cfg["agents"]:
                a["name"] = names[a["agent_id"]]
    elif factor in ("cognitive_pair", "cognitive_budget"):
        if factor == "cognitive_budget":
            cfg["cognition"]["budget_days"] = 2
        cfg["agents"] = [dict(a, initial_location_id="old-lib-desks", relationships={}, initial_memories=[])
                         for a in cfg["agents"] if a["agent_id"] in ("li-mu", "chen-yu")]
        cfg["activities"] = []
    elif factor in ("cognitive60", "cognitive120"):
        multiplier = int(factor.removeprefix("cognitive"))
        cfg["campus_clock"]["time_multiplier"] = multiplier
        cfg["cognition"]["budget_days"] = 3
        cfg["activities"] = []
    elif factor in ("public", "cognitive_public"):
        locations = dict(zip(
            ("shen-zhixing", "chen-yu", "li-mu", "gu-ze", "lin-xia", "wang-yue", "zhao-hang"),
            ("auditorium-stage", "auditorium-hearth", "auditorium-seats", "auditorium-hearth",
             "dorm-301-beds", "auditorium-seats", "dorm-301-beds"),
        ))
        cfg["agents"] = [dict(a, initial_location_id=locations[a["agent_id"]], relationships={})
                         for a in cfg["agents"] if a["agent_id"] in locations]
        cfg["activities"] = [dict(cfg["activities"][0], starts_at_ms=1000, ends_at_ms=91000)]
    elif factor in (None, "cognitive"):
        cfg["agents"] = cfg["agents"][:1]
        cfg["activities"] = [a for a in cfg["activities"]
                             if a.get("host_agent_id") in (None, cfg["agents"][0]["agent_id"])]
    await build_experiment_service(sessions).create(exp, exp, cfg)
    await build_run_creation_service(sessions).create(run_id, exp)
    processor = CommandProcessor(lambda: PostgresUnitOfWork(sessions), RuntimeCommandCodec(), snapshot_interval=5 if factor in ("public", "cognitive_public") else 100)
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


@pytest.mark.parametrize("campus", ["overlap"], indirect=True)
async def test_public_overlapping_openings_during_model_call(campus):
    from app.domain.decisions import ActionProposal

    sessions, rid, processor, send, _ = campus
    view = await PostgresWorkbenchQueries(sessions).state(rid)
    student = next(a.agent_id for a in view.agents if a.name == "陈宇")
    jobs = PostgresRuleJobStore(sessions)
    reader = PostgresRuleContextReader(sessions, llm_enabled=True)
    await send(CommandKind.PUBLISH_NOTICE, {"content": "开始", "recipient_agent_ids": [student]})
    await jobs.observe(next(e for e in await events(sessions, rid) if e.type == EventType.NOTICE_PUBLISHED))
    claim = await jobs.claim()
    assert claim.agent_id == student
    ctx = await reader.load(rid, student)
    assert await jobs.record_context(claim, ctx)
    await processor.advance_time(rid, 1000)
    for activity in view.activities:
        host = await reader.load(rid, activity.host_agent_id)
        await send(CommandKind.PROPOSE_ACTION, dict(
            run_epoch=host.run_epoch, agent_plan_version=host.agent_plan_version,
            expires_at_sim_time_ms=60000, resource_revisions=[],
            proposal=dict(agent_id=host.agent_id, source="model", action="JOIN_ACTIVITY",
                          target=activity.activity_id, summary="开讲", message=activity.activity_id)))
    openings = [e for e in await events(sessions, rid) if e.payload.get("public_speech")]
    assert len(openings) == 2 and openings[0].sim_time_ms == openings[1].sim_time_ms
    for event in reversed(openings):
        await jobs.observe(event)
    assert await jobs.complete(claim, ctx, ActionProposal(
        agent_id=student, source="model", action="WAIT", target=None, duration_ms=5000, summary="阅读"))
    async with sessions() as session:
        pending, = (await session.scalars(select(DecisionJob).where(
            DecisionJob.run_id == rid, DecisionJob.agent_id == student, DecisionJob.job_id != claim.job_id))).all()
        assert pending.input_context["activity_stimuli"] == {
            e.payload["activity_id"]: e.seq for e in openings}


@pytest.mark.parametrize("campus", [60, 120], indirect=True)
async def test_public_midnight_paused_scheduler_restart(campus):
    from app.application.scheduler import Scheduler

    sessions, rid, processor, send, factor = campus
    queries = PostgresWorkbenchQueries(sessions)
    midnight = 18 * 3600000 // factor
    hour = 3600000 // factor
    await processor.advance_time(rid, midnight - hour)
    view = await queries.state(rid)
    assert len(view.agents) == 17
    for agent in view.agents:
        await send(CommandKind.PROPOSE_ACTION, dict(
            run_epoch=view.run_epoch, agent_plan_version=agent.plan_version,
            expires_at_sim_time_ms=midnight, resource_revisions=[],
            proposal=dict(agent_id=agent.agent_id, source="model", action="WAIT", activity_kind="sleep",
                          duration_ms=2 * hour, target=None, summary="跨日睡眠")))
    await processor.advance_time(rid, hour)
    await send(CommandKind.PAUSE)
    wall = 0
    scheduler = Scheduler(PostgresSchedulerSource(sessions),
                          CommandProcessor(lambda: PostgresUnitOfWork(sessions), RuntimeCommandCodec()),
                          monotonic=lambda: wall)
    await scheduler.recover()
    wall = 300
    await scheduler.tick()
    paused = await queries.state(rid)
    assert paused.status == "PAUSED" and paused.sim_time_ms == midnight
    assert all(a.is_sleeping and a.expected_wake_at_sim_time_ms == midnight + hour for a in paused.agents)
    await send(CommandKind.RESUME)
    await scheduler.tick()
    assert (await queries.state(rid)).sim_time_ms == midnight
    wall += hour // 1000
    await scheduler.tick()
    awake = await queries.state(rid)
    assert awake.sim_time_ms == midnight + hour and not any(a.is_sleeping for a in awake.agents)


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
        assert len(versions) == 2 and all(v.endswith("-routine-4") for v in versions)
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


async def test_diagnostics_invalid_calls_and_rejected_fallback(campus):
    from app.diagnostics import report
    from app.infrastructure.postgres.decision_reads import DecisionReadService

    sessions, rid, processor, _, _ = campus

    class Fake:
        async def generate(self, request):
            return ModelResponse(text='{"action":"WAIT","target":"private-body"}',
                                 input_tokens=1, output_tokens=1)

    class Offline:
        async def add(self, *args):
            raise ConnectionError

    budget = PostgresBudgetCoordinator(sessions, samples=Offline())
    jobs = PostgresRuleJobStore(sessions, budget=budget)
    worker = RuleJobWorker(jobs, PostgresRuleContextReader(sessions, llm_enabled=True),
                           DecisionService(LLMDecisionStrategy(Fake()), budget=budget))
    for event in await events(sessions, rid):
        await jobs.observe(event)
    await worker.process_once()
    # Both responses fail validation. The fallback expires independently in the command queue.
    await processor.advance_time(rid, 61000)
    assert (await processor.process_next(rid)).status == ProcessStatus.REJECTED
    async with sessions() as session:
        data = await report(session, rid)
    assert "private-body" not in str(data)
    assert len(data["invalid_outputs"]) == 2
    assert {r["diagnostic"]["detail"] for r in data["invalid_outputs"]} == {
        "schedule_items_type", "wait_has_target"}
    rejection, = data["rejections"]
    assert rejection["rejection_reason"] == "proposal_expired" and rejection["source"] == "rule"
    assert rejection["timing"]["elapsed_ms"] == 61000
    assert {r["job_id"] for r in data["invalid_outputs"]} == {rejection["job_id"]}
    queries = PostgresWorkbenchQueries(sessions, DecisionReadService(sessions))
    state = await queries.state(rid)
    metrics = await queries.metrics(rid)
    status = state.rule_status
    assert status.status == "ok" and status.model_dump() == data["counts"]
    assert status.failed_jobs == metrics.decisions.failed_jobs == 0
    assert status.invalid_output == metrics.model_calls.invalid_output == 2
    assert status.rejected_proposals == metrics.decisions.rejected_proposals == 1
    assert "output_errors" not in state.model_dump_json()
    assert "rejection_timing" not in str(await events(sessions, rid))


async def test_diagnostics_deadline_crossed_with_original_action_still_registered(campus):
    from app.diagnostics import run

    sessions, rid, processor, _, _ = campus
    budget = PostgresBudgetCoordinator(sessions)
    jobs = PostgresRuleJobStore(sessions, budget=budget)

    class Fake:
        async def generate(self, request):
            text = ('{"schedule_items":[{"after_minutes":10,"target_location_id":"old-lib-desks"}]}'
                    if request.max_output_tokens == 2048 else
                    '{"action":"WAIT","duration_minutes":13,"activity_kind":"study"}')
            return ModelResponse(text=text, input_tokens=1, output_tokens=1)

    worker = RuleJobWorker(jobs, PostgresRuleContextReader(sessions, llm_enabled=True),
                           DecisionService(LLMDecisionStrategy(Fake()), budget=budget))
    for event in await events(sessions, rid):
        await jobs.observe(event)
    await worker.process_once()
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    await processor.advance_time(rid, 10000)
    assert await jobs.wake_due() == 1
    await worker.process_once()
    await processor.advance_time(rid, 3100)
    assert (await processor.process_next(rid)).status == ProcessStatus.REJECTED
    data = await run("report", rid)
    rejection, = data["rejections"]
    assert rejection["rejection_reason"] == "actor_busy" and not data["invalid_outputs"]
    timing = rejection["timing"]
    assert timing["trigger"] == "ScheduleDue" and timing["current_action"] == "WAIT"
    assert timing["current_action_id"] == timing["observed_action_id"] and not timing["action_changed"]
    assert timing["remaining_at_observation_ms"] == 3000 and timing["remaining_at_rejection_ms"] == -100


async def test_hybrid_action_tail_guard_defers_wake_and_claim_until_completion(campus):
    from app.diagnostics import run

    sessions, rid, processor, _, _ = campus
    budget = PostgresBudgetCoordinator(sessions)
    jobs = PostgresRuleJobStore(sessions, budget=budget)
    source = PostgresSchedulerSource(sessions)

    # Case 1: ScheduleDue falls within the 2000ms tail of an active WAIT (10m schedule vs 11m WAIT -> 1000ms left).
    # wake_due() must defer instead of racing CompleteAction; once ActionCompleted arrives, decision succeeds cleanly.
    class TailWaitModel:
        def __init__(self):
            self.decisions = 0

        async def generate(self, request):
            if request.max_output_tokens == 2048:
                return ModelResponse(
                    text='{"schedule_items":[{"after_minutes":10,"target_location_id":"old-lib-desks"}]}',
                    input_tokens=1, output_tokens=1,
                )
            self.decisions += 1
            if self.decisions == 1:
                return ModelResponse(
                    text='{"action":"WAIT","duration_minutes":11,"activity_kind":"study"}',
                    input_tokens=1, output_tokens=1,
                )
            return ModelResponse(
                text='{"action":"MOVE","target":"old-lib-desks"}',
                input_tokens=1, output_tokens=1,
            )

    model = TailWaitModel()
    worker = RuleJobWorker(jobs, PostgresRuleContextReader(sessions, llm_enabled=True),
                           DecisionService(LLMDecisionStrategy(model), budget=budget))
    last_seq = 0
    for event in await events(sessions, rid, last_seq):
        last_seq = event.seq
        await jobs.observe(event)
    await worker.process_once()
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED

    await processor.advance_time(rid, 10000)
    assert await jobs.wake_due() == 0
    assert model.decisions == 1

    await processor.advance_time(rid, 1000)
    due = await source.due_actions(rid)
    assert len(due) == 1
    await source.enqueue_completion(due[0])
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    for event in await events(sessions, rid, last_seq):
        last_seq = event.seq
        await jobs.observe(event)
    assert await worker.process_once() == 1
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    assert model.decisions == 2

    # Case 2: A ScheduleDue job enqueued outside the tail window enters the tail window before claim().
    # claim() defers it until CompleteAction settles, then cancels obsolete ScheduleDue and promotes ActionCompleted.
    class QueuedTailModel:
        async def generate(self, request):
            return ModelResponse(
                text=(
                    '{"action":"WAIT","duration_minutes":8,"activity_kind":"rest",'
                    '"schedule_updates":[{"op":"add","after_minutes":5,'
                    '"target_location_id":"canteen-counter","description":"去食堂","priority":"normal"}]}'
                ),
                input_tokens=1, output_tokens=1,
            )

    # Complete the MOVE first so actor is idle and starts a fresh 8m WAIT with a 5m schedule.
    await processor.advance_time(rid, 20000)
    for action in await source.due_actions(rid):
        await source.enqueue_completion(action)
        assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    for event in await events(sessions, rid, last_seq):
        last_seq = event.seq
        await jobs.observe(event)
    worker2 = RuleJobWorker(jobs, PostgresRuleContextReader(sessions, llm_enabled=True),
                            DecisionService(LLMDecisionStrategy(QueuedTailModel()), budget=budget))
    assert await worker2.process_once() == 1
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED

    # At +5000ms (3000ms remaining > 2000ms guard), wake_due() enqueues the job.
    await processor.advance_time(rid, 5000)
    assert await jobs.wake_due() == 1
    # Before claim(), sim time advances 2000ms so only 1000ms remain -> claim() defers!
    await processor.advance_time(rid, 2000)
    assert await jobs.claim() is None

    # After the remaining 1000ms, CompleteAction settles and ActionCompleted promotes cleanly with zero rejections.
    await processor.advance_time(rid, 1000)
    for action in await source.due_actions(rid):
        await source.enqueue_completion(action)
        assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    for event in await events(sessions, rid, last_seq):
        last_seq = event.seq
        await jobs.observe(event)
    assert await jobs.claim() is None
    claim = await jobs.claim()
    assert claim is not None and claim.source_event_type == "ActionCompleted"
    report_data = await run("report", rid)
    assert report_data["rejections"] == [] and report_data["invalid_outputs"] == []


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


@pytest.mark.parametrize("campus", ["public"], indirect=True)
async def test_public_early_join_is_success_then_one_fresh_host_decision(campus):
    sessions, rid, processor, send, _ = campus
    queries = PostgresWorkbenchQueries(sessions)
    host = (await queries.state(rid)).activities[0].host_agent_id
    jobs = PostgresRuleJobStore(sessions)
    reader = PostgresRuleContextReader(sessions, llm_enabled=True)
    source = PostgresSchedulerSource(sessions)
    actions = []

    class Fake:
        async def generate(self, request):
            if request.max_output_tokens == 2048:
                text = '{"schedule_items":[]}'
            else:
                actions.append(request)
                words = "过早发言" if len(actions) == 1 else "正式开场"
                text = '{"action":"JOIN_ACTIVITY","target":"tsinghua-lecture","message":"' + words + '"}'
            return ModelResponse(text=text, input_tokens=1, output_tokens=1)

    worker = RuleJobWorker(jobs, reader, DecisionService(LLMDecisionStrategy(Fake()),
                                                        budget=PostgresBudgetCoordinator(sessions)))
    await send(CommandKind.PUBLISH_NOTICE, {"content": "讲座", "recipient_agent_ids": [host]})
    notice = next(e for e in await events(sessions, rid) if e.type == EventType.NOTICE_PUBLISHED)
    assert await jobs.observe(notice)
    assert await worker.process_once() == 1
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    ctx = await reader.load(rid, host)
    assert ctx.consecutive_failures == 0 and ctx.ongoing_action.type == "WAIT"
    assert ctx.ongoing_action.ends_at_ms == 1000 and not ctx.ongoing_action.activity_id
    assert not (await queries.state(rid)).activities[0].participant_count
    await processor.advance_time(rid, 1000)
    assert await jobs.wake_due() == 0
    due, = await source.due_actions(rid)
    await source.enqueue_completion(due)
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    done = next(e for e in await events(sessions, rid) if e.type == EventType.ACTION_COMPLETED)
    assert await jobs.observe(done) and not await jobs.observe(done)
    assert await jobs.wake_due() == 0
    assert await worker.process_once() == 1
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    assert await worker.process_once() == 0
    committed = await events(sessions, rid)
    assert len(actions) == 2 and all("过早发言" not in e.model_dump_json() for e in committed)
    opened, = [e for e in committed if e.payload.get("public_speech")]
    assert opened.payload["public_speech"]["message"] == "正式开场"
    async with sessions() as session:
        calls = (await session.scalars(select(ModelCall).where(ModelCall.run_id == rid))).all()
        assert all(c.request_status == "succeeded" and not c.error_code for c in calls)
        assert sum(c.prompt_version == "campus-v3-unified-2-routine-4" for c in calls) == 2
        assert (await session.get(Run, rid)).model_requests_reserved == 0
    replay = ReplayService.from_source(PostgresReplayStore(sessions))
    assert (await replay.view_at(rid, seq=opened.seq-1)).state.activities[0].speech_count == 0
    assert (await replay.view_at(rid, seq=opened.seq)).state.activities == (await queries.state(rid)).activities


@pytest.mark.parametrize("campus", ["public", "cognitive_public"], indirect=True)
async def test_public_speech_delivery_and_replay(campus):
    import json
    from app.cognition.prompts import build_decision_request

    sessions, rid, processor, send, _ = campus
    queries = PostgresWorkbenchQueries(sessions)
    run = await queries.state(rid)
    ids = {a.name: a.agent_id for a in run.agents}
    assert run.activities[0].host_agent_id == ids["沈知行"]
    jobs = PostgresRuleJobStore(sessions)
    reader = PostgresRuleContextReader(sessions, llm_enabled=True)
    source = PostgresSchedulerSource(sessions)
    messages = ["青梧47", "松影26", "北窗计划"]
    stage = 0

    class Scripted:
        async def generate(self, request):
            name = ("沈知行" if request.prompt.startswith("主持人 沈知行") else
                    request.prompt.split("【我的身份】")[1].strip().split("(")[0])
            if request.max_output_tokens == 2048:
                result = {"schedule_items": []}
            elif stage == 0:
                assert not any(m in request.prompt for m in messages)
                result = dict(action="WAIT", duration_minutes=120, activity_kind="sleep" if name == "王悦" else "study")
            elif name == "沈知行":
                result = dict(action="JOIN_ACTIVITY", target="tsinghua-lecture") if stage == 1 else {}
                if stage > 1:
                    assert "只返回一个 JSON 对象" in request.system_prompt
                result["message"] = messages[stage-1]
            elif name in ("陈宇", "李沐", "林夏"):
                result = dict(action="JOIN_ACTIVITY", target="tsinghua-lecture")
                if name == "李沐":
                    result["duration_minutes"] = 5
            else:
                result = dict(continue_current=True)
            return ModelResponse(text=json.dumps(result), input_tokens=1, output_tokens=1)

    worker = RuleJobWorker(jobs, reader, DecisionService(LLMDecisionStrategy(Scripted()),
                                                        budget=PostgresBudgetCoordinator(sessions)))

    async def drain():
        while await worker.process_once():
            while (res := await processor.process_next(rid)).status != ProcessStatus.IDLE:
                assert res.status == ProcessStatus.APPLIED, res

    async def complete():
        for due in await source.due_actions(rid):
            await source.enqueue_completion(due)
            assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED

    async def move(name, target="auditorium-seats"):
        ctx = await reader.load(rid, ids[name])
        await send(CommandKind.PROPOSE_ACTION, dict(
            run_epoch=ctx.run_epoch, agent_plan_version=ctx.agent_plan_version,
            expires_at_sim_time_ms=ctx.sim_time_ms + 60000, resource_revisions=[[target, 0]],
            proposal=dict(agent_id=ids[name], source="model", action="MOVE",
                          target=target, summary="入场")))
        moving = (await reader.load(rid, ids[name])).current_action
        await processor.advance_time(rid, moving.ends_at_ms-ctx.sim_time_ms)
        await complete()

    for event in await events(sessions, rid):
        await jobs.observe(event)
    await drain()
    for stage in (1, 2, 3):
        now = (await queries.state(rid)).sim_time_ms
        await processor.advance_time(rid, 1000+(stage-1)*25000-now)
        await complete()
        async with sessions() as session:
            host = await session.get(AgentState, (rid, ids["沈知行"]))
            debug = (stage, host.action_type, host.plan.get("wake_reasons"), host.plan.get("next_evaluation_at_sim_time_ms"))
        assert await jobs.wake_due() == 1, debug
        assert await jobs.wake_due() == 0
        await drain()
        speech = (await queries.events(rid, 0, 10, activity_id="tsinghua-lecture", public_speech=True)).items
        assert len(speech) == stage
        event = speech[-1]
        assert event.payload["public_speech"]["message"] == messages[stage-1]
        # Read before cognition receipt to exercise the transactional gap repair.
        ctx = await reader.load(rid, ids["陈宇"])
        assert messages[stage-1] in build_decision_request(ctx).prompt
        store = PostgresObservationStore(sessions)
        if stage == 2 and os.getenv("RUN_REDIS_TESTS") == "1":
            from redis.asyncio import Redis
            from app.infrastructure.redis.transport import EventHub, RedisStreamTransport
            redis = Redis.from_url(Settings().redis_url.get_secret_value(), decode_responses=True)
            stream = "campus:test:speech:" + rid
            recorded = []
            class FailAfterCommit:
                observer_id = "cognition"

                async def on_event(self, delivered):
                    recorded.append(await store.record(delivered, ()))
                    if len(recorded) == 1:
                        raise ConnectionError("before ack")
            try:
                hub = EventHub()
                hub.subscribe(event.type, FailAfterCommit())
                transport = RedisStreamTransport(redis, stream_name=stream, retry_idle_ms=0)
                await transport.publish(event)
                assert await transport.consume_once("cognition", "first", hub) == 0
                assert await transport.consume_once("cognition", "next", hub) == 1
                assert recorded == [True, False]
                assert (await redis.xpending(stream, "cognition"))["pending"] == 0
            finally:
                await redis.delete(stream)
                await redis.aclose()
        elif stage == 3:
            from app.cognition.observers import CognitionObserver
            from app.infrastructure.redis.transport import EventHub, reconcile_once
            hub = EventHub()
            hub.subscribe(event.type, CognitionObserver(store))
            assert await reconcile_once(sessions, "cognition", hub, limit=1000) > 0
            assert await reconcile_once(sessions, "cognition", hub, limit=1000) == 0
        else:
            assert await store.record(event, ())
        assert not await store.record(event, ())
        if stage == 1:
            await jobs.observe(event)
            await drain()
        if stage == 2:
            await move("林夏")
            arrival = [e for e in await events(sessions, rid) if e.type == EventType.AGENT_ARRIVED][-1]
            await jobs.observe(arrival)
            await drain()

    replay = ReplayService.from_source(PostgresReplayStore(sessions))
    class NoSnapshots(PostgresReplayStore):
        async def load_nearest_snapshot(self, run_id, seq):
            return None
    live = await queries.state(rid)
    snap = await replay.view_at(rid, seq=live.last_seq)
    full = await ReplayService.from_source(NoSnapshots(sessions)).view_at(rid, seq=live.last_seq)
    assert snap.snapshot_seq_used and live.activities == full.state.activities == snap.state.activities
    assert live.agents == full.state.agents == snap.state.agents
    matrix = {"沈知行": "111", "陈宇": "111", "李沐": "100", "林夏": "001",
              "顾泽": "100", "王悦": "000", "赵航": "000"}
    for name, bits in matrix.items():
        ctx = await reader.load(rid, ids[name])
        prompt = build_decision_request(ctx).prompt
        for bit, event, text in zip(bits, speech, messages):
            assert (ids[name] in event.payload["public_speech"]["recipient_agent_ids"]) == (bit == "1")
            assert (text in prompt) == (bit == "1")
            early = await replay.agent_at(rid, ids[name], at_seq=event.seq-1)
            assert not any(text in m.content for m in early.memories)
        async with sessions() as session:
            rows = (await session.scalars(select(Memory).where(
                Memory.run_id == rid, Memory.agent_id == ids[name],
                Memory.source_event_id.in_([e.event_id for e in speech])))).all()
            assert len(rows) == bits.count("1")
            assert all(m.importance == 6 and m.topics == ["public_speech", "tsinghua-lecture", ids["沈知行"]]
                       for m in rows)
    await move("赵航", "auditorium-hearth")
    ctx = await reader.load(rid, ids["陈宇"])
    await send(CommandKind.PROPOSE_ACTION, dict(
        run_epoch=ctx.run_epoch, agent_plan_version=ctx.agent_plan_version,
        expires_at_sim_time_ms=ctx.sim_time_ms+60000, resource_revisions=[],
        proposal=dict(agent_id=ids["陈宇"], source="model", action="TALK",
                      target=ids["赵航"], message="我听到松影26", summary="转述")))
    talk = next(e for e in await events(sessions, rid) if e.type == EventType.MESSAGE_DELIVERED)
    await jobs.observe(talk)
    listener = await reader.load(rid, ids["赵航"])
    assert any("陈宇" in m.content and "松影26" in m.content for m in listener.retrieved_memories)
    assert "我听到松影26" not in build_decision_request(await reader.load(rid, ids["顾泽"])).prompt
    if os.getenv("EXPORT_PHASE2_FIXTURE") == "1":
        from pathlib import Path
        from runpy import run_path
        backend = Path(__file__).resolve().parents[1]
        report = run_path(str(backend / "scripts" / "phase2_report.py"))
        await report["export"](sessions, rid, backend.parent / "docs" / "stage7-phase2-fixture.html", fixture=True)
