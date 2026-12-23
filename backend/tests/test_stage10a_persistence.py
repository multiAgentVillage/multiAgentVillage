"""Real transaction boundaries with isolated PostgreSQL, no paid inference."""
import pytest
from sqlalchemy import select

from test_stage7_persistence import (
    campus, events, PostgresBudgetCoordinator, PostgresRuleJobStore, PostgresRuleContextReader,
    RuleJobWorker, DecisionService, LLMDecisionStrategy, ModelResponse, ProcessStatus, CommandKind,
    PostgresSchedulerSource, PostgresReplayStore, ReplayService, Run,
)
from app.infrastructure.postgres.models import CognitiveEntry, DecisionJob, ModelCall

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("campus", ["cognitive"], indirect=True)
async def test_commit_only_history(campus):
    sessions, rid, processor, send, _ = campus
    budget = PostgresBudgetCoordinator(sessions)
    jobs = PostgresRuleJobStore(sessions, budget=budget)
    reader = PostgresRuleContextReader(sessions, llm_enabled=False)
    worker = RuleJobWorker(jobs, reader, DecisionService(budget=budget))
    for e in await events(sessions, rid):
        await jobs.observe(e)
    await worker.process_once()
    async with sessions() as session:
        job = (await session.scalars(select(DecisionJob).where(DecisionJob.run_id == rid))).one()
        actor = job.agent_id
    assert not (await reader.load(rid, actor)).cognition.turns
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    first = (await reader.load(rid, actor)).cognition
    assert len(first.turns) == 1 and "规则代行" in first.turns[0][1]
    for e in reversed(await events(sessions, rid)):
        await jobs.observe(e)
        await jobs.observe(e)
    assert (await reader.load(rid, actor)).cognition.turns == first.turns


@pytest.mark.parametrize("campus", ["cognitive_pair"], indirect=True)
async def test_delivered_promise_single_wake_and_no_early_replay(campus):
    sessions, rid, processor, send, _ = campus
    jobs = PostgresRuleJobStore(sessions)
    reader = PostgresRuleContextReader(sessions, llm_enabled=True)
    for e in await events(sessions, rid):
        await jobs.observe(e)
    claim = await jobs.claim()
    ctx = await reader.load(rid, claim.agent_id)
    peer = ctx.nearby_agents[0].agent_id
    await jobs.record_context(claim, ctx)
    from app.cognition.prompts import parse_llm_decision
    import json
    proposal = parse_llm_decision(json.dumps(dict(action="TALK", target=peer, message="好，七点一起看展。",
        end_conversation=True, personal=[dict(kind="promise", text="七点一起看展", at="2026-09-07T07:00")])), ctx)
    assert await jobs.complete(claim, ctx, proposal.proposal)
    assert not (await reader.load(rid, claim.agent_id)).cognition.notes
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    msg = next(e for e in await events(sessions, rid) if e.type == "MessageDelivered")
    assert not (await reader.load(rid, peer)).cognition.notes
    note, = (await reader.load(rid, claim.agent_id)).cognition.notes
    assert note.peer == peer and note.due_ms == 50000
    replay = ReplayService.from_source(PostgresReplayStore(sessions))
    early = await replay.agent_at(rid, claim.agent_id, at_seq=msg.seq-1)
    late = await replay.agent_at(rid, claim.agent_id, at_seq=msg.seq)
    assert not any(m.category == "本人约定" for m in early.memories)
    assert any(m.category == "本人约定" for m in late.memories)
    await processor.advance_time(rid, 49999)
    source = PostgresSchedulerSource(sessions)
    for due in await source.due_actions(rid):
        await source.enqueue_completion(due)
        assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    assert not await jobs.wake_due()
    await processor.advance_time(rid, 1)
    assert await jobs.wake_due() == 1
    assert not await jobs.wake_due()
    await RuleJobWorker(jobs, reader, DecisionService()).process_once()
    while (res := await processor.process_next(rid)).status != ProcessStatus.IDLE:
        assert res.status == ProcessStatus.APPLIED
    assert not await jobs.wake_due()
    assert (await reader.load(rid, claim.agent_id)).cognition.notes[0].status == "reminded"


@pytest.mark.parametrize("campus", ["cognitive"], indirect=True)
async def test_reflection_audit_commit_and_replay(campus):
    import json
    import re
    sessions, rid, processor, send, _ = campus
    jobs = PostgresRuleJobStore(sessions)
    reader = PostgresRuleContextReader(sessions, llm_enabled=True)
    async with sessions() as session:
        aid = (await session.get(Run, rid)).config_snapshot["agents"][0]["agent_id"]
    for i in range(8):
        await send(CommandKind.PUBLISH_NOTICE, dict(content=f"资料{i}", recipient_agent_ids=[aid]))
    for event in await events(sessions, rid):
        await jobs.observe(event)
    original = await reader.load(rid, aid)
    ref = next(m.memory_id for m in original.retrieved_memories if m.content.startswith("资料"))

    class Fake:
        async def generate(self, request):
            if request.max_output_tokens == 512:
                refs = re.findall(r"mem-[0-9a-f-]+", request.prompt)[:2]
                data = dict(notes=[dict(kind="insight", text="两项说法可能有关", refs=refs)])
            elif request.max_output_tokens == 2048:
                data = dict(schedule_items=[])
            else:
                data = dict(action="WAIT", activity_kind="study", duration_minutes=30,
                            personal=[dict(kind="goal", text="整理笔记")],
                            memory_importance_updates=[dict(memory_id=ref, importance=9)])
            return ModelResponse(text=json.dumps(data), input_tokens=12, output_tokens=7,
                                 model_name="resolved-test-model", model_version="test-revision")
    service = DecisionService(LLMDecisionStrategy(Fake()), budget=PostgresBudgetCoordinator(sessions))
    await RuleJobWorker(jobs, reader, service).process_once()
    assert not (await reader.load(rid, aid)).cognition.notes
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    ctx = await reader.load(rid, aid)
    assert {n.kind for n in ctx.cognition.notes} == {"insight", "goal"}
    async with sessions() as session:
        run = await session.get(Run, rid)
        assert run.model_requests_reserved == 0 and run.model_requests_used == 3
        assert len((await session.scalars(select(ModelCall).where(ModelCall.run_id == rid))).all()) == 3
    rec = next(e for e in await events(sessions, rid) if e.type == "DecisionRecorded")
    assert "整理笔记" not in str(rec.payload)
    store = PostgresReplayStore(sessions)
    old = await store.memories_until_seq(rid, aid, rec.seq-1)
    new = await store.memories_until_seq(rid, aid, rec.seq)
    assert next(m.importance for m in old if m.memory_id == ref) == 5
    assert next(m.importance for m in new if m.memory_id == ref) == 9
    assert not any(m.category == "个人推断" for m in old)
    assert any(m.category == "个人推断" for m in new)

    from app.stage10a_report import report
    async with sessions() as session:
        data = await report(session, rid, evidence=True)
    assert data["accounting"]["phases"] == {"compact": 1, "plan": 1, "decision": 1}
    assert data["accounting"]["known_input"] == 36
    assert {(c["model"], c["version"]) for c in data["calls"]} == {("resolved-test-model", "test-revision")}
    assert data["memories"] and data["events"] and data["jobs"]
    assert "整理笔记" in json.dumps(data["revisions"], ensure_ascii=False)
    assert "input_context" not in json.dumps(data)


@pytest.mark.parametrize("campus", ["cognitive"], indirect=True)
async def test_template_install_is_idempotent(campus):
    from app.stage10a_pair import install, IDS, Experiment, AgentProfile
    from sqlalchemy import delete
    sessions = campus[0]
    async with sessions() as session:
        if await session.scalar(select(Experiment).where(Experiment.experiment_id.in_(IDS))):
            pytest.skip("Existing templates in test database")
    assert await install(sessions) == dict.fromkeys(IDS, "created")
    try:
        assert await install(sessions) == dict.fromkeys(IDS, "unchanged")
    finally:
        async with sessions.begin() as session:
            for table in (AgentProfile, Experiment):
                await session.execute(delete(table).where(table.experiment_id.in_(IDS)))


@pytest.mark.parametrize("campus", ["cognitive60", "cognitive120"], indirect=True)
async def test_two_days_restart_and_bounded_request_history(campus):
    """17 actors, two midnights, deterministic action-boundary time, no paid requests."""
    import json
    from collections import Counter
    from app.infrastructure.postgres.workbench import PostgresWorkbenchQueries
    sessions, rid, processor, send, factor = campus
    multiplier = int(factor.removeprefix("cognitive"))
    delta = 360*60000//multiplier
    counts = Counter()

    class Script:
        async def generate(self, request):
            counts[request.max_output_tokens] += 1
            assert len(request.history) <= 4
            if request.max_output_tokens == 2048:
                data = {"schedule_items":[]}
            elif request.max_output_tokens == 512:
                data = {"notes":[]}
            else:
                data = dict(action="WAIT", duration_minutes=360,
                            activity_kind="sleep" if tick in (3,7) else "study",
                            activity_description="休息" if tick in (3,7) else "自习")
                if tick == 0:
                    data["personal"] = [dict(kind="goal", text="对照昨日的观察")]
                if tick > 0:
                    assert "对照昨日的观察" in request.prompt and len(request.history) == min(tick,4)
            return ModelResponse(text=json.dumps(data), input_tokens=5, output_tokens=1)

    last = 0
    for tick in range(9):
        jobs = PostgresRuleJobStore(sessions)
        scheduler = PostgresSchedulerSource(sessions)
        if tick:
            await processor.advance_time(rid, delta)
            due = await scheduler.due_actions(rid)
            assert len(due) == 17
            for d in due:
                await scheduler.enqueue_completion(d)
                assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
        if tick in (3, 7):
            await send(CommandKind.PAUSE)
            await send(CommandKind.RESUME)
        for event in await events(sessions, rid, last):
            last = event.seq
            await jobs.observe(event)
        worker = RuleJobWorker(jobs, PostgresRuleContextReader(sessions, llm_enabled=True),
            DecisionService(LLMDecisionStrategy(Script()), budget=PostgresBudgetCoordinator(sessions)))
        assert await worker.process_once(limit=32) == 17
        while (result := await processor.process_next(rid)).status != ProcessStatus.IDLE:
            assert result.status == ProcessStatus.APPLIED
        live = await PostgresWorkbenchQueries(sessions).state(rid)
        assert all(a.is_sleeping == (tick in (3,7)) for a in live.agents)
        assert counts[768] == (tick+1)*17
    async with sessions() as session:
        calls = (await session.scalars(select(ModelCall).where(ModelCall.run_id == rid))).all()
        assert all(c.request_status == "succeeded" and not c.error_code for c in calls)
        run = await session.get(Run, rid)
        assert run.model_requests_used == len(calls) and run.model_requests_reserved == 0
        assert run.model_requests_used <= 2000
    assert live.campus_time == "2026-09-09T06:00"
    replay = ReplayService.from_source(PostgresReplayStore(sessions))
    assert (await replay.view_at(rid, seq=live.last_seq)).state.agents == live.agents


@pytest.mark.parametrize("campus", ["cognitive"], indirect=True)
@pytest.mark.parametrize("failure", ["timeout", "invalid"])
async def test_reflection_failure_does_not_block_decision(campus, failure):
    from app.ports.model_gateway import ModelTimeout
    sessions, rid, processor, send, _ = campus
    jobs = PostgresRuleJobStore(sessions)
    reader = PostgresRuleContextReader(sessions, llm_enabled=True)
    async with sessions() as session:
        aid = (await session.get(Run, rid)).config_snapshot["agents"][0]["agent_id"]
    for i in range(8):
        await send(CommandKind.PUBLISH_NOTICE, dict(content=f"资料{i}", recipient_agent_ids=[aid]))
    for event in await events(sessions, rid):
        await jobs.observe(event)
    attempts = []

    class Fake:
        async def generate(self, request):
            attempts.append(request.max_output_tokens)
            if request.max_output_tokens == 512:
                if failure == "timeout":
                    raise ModelTimeout()
                text = '{"notes":[{"kind":"insight","refs":["foreign"],"text":"伪造"}]}'
            elif request.max_output_tokens == 2048:
                text = '{"schedule_items":[]}'
            else:
                text = '{"action":"WAIT","activity_kind":"study","duration_minutes":10}'
            return ModelResponse(text=text, input_tokens=15, output_tokens=9)

    service = DecisionService(LLMDecisionStrategy(Fake()), budget=PostgresBudgetCoordinator(sessions))
    await RuleJobWorker(jobs, reader, service).process_once()
    assert attempts == [512, 2048, 768]
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    ctx = await reader.load(rid, aid)
    assert not ctx.cognition.notes and len(ctx.cognition.evidence) == 8 and not ctx.consecutive_failures
    async with sessions() as session:
        run = await session.get(Run, rid)
        assert run.model_requests_used == 3 and run.model_requests_reserved == 0
        error = await session.scalar(select(ModelCall.error_code).where(
            ModelCall.run_id == rid, ModelCall.prompt_version == "campus-compact-1"))
        assert error


@pytest.mark.parametrize("campus", ["cognitive"], indirect=True)
async def test_bounded_same_event_history(campus):
    """Ten thousand derived records at one event exercise ties at both window boundaries."""
    import time
    from sqlalchemy import insert
    from app.infrastructure.postgres.models import Memory
    from app.cognition.continuity import compact_request, parse_compact
    sessions, rid, _, send, _ = campus
    async with sessions() as session:
        aid = (await session.get(Run, rid)).config_snapshot["agents"][0]["agent_id"]
    await send(CommandKind.PUBLISH_NOTICE, dict(content="历史材料", recipient_agent_ids=[aid]))
    event = next(e for e in await events(sessions, rid) if e.type == "NoticePublished")
    async with sessions.begin() as session:
        await session.execute(insert(Memory), [
            dict(memory_id=f"item-{rid}-{i:05}", run_id=rid, agent_id=aid, source_event_id=event.event_id,
                 sim_time_ms=event.sim_time_ms, importance=5, topics=["notice"], content=f"历史条目{i}")
            for i in range(10000)])
    reader = PostgresRuleContextReader(sessions, llm_enabled=True)
    samples = []
    for _ in range(20):
        start = time.perf_counter()
        ctx = await reader.load(rid, aid)
        samples.append(round((time.perf_counter()-start)*1000, 1))
        assert len(ctx.cognition.evidence) == 24 and len(ctx.retrieved_memories) == 12
        assert ctx.cognition.evidence[-1].memory_id.endswith("00000")
    _, shown, prior = compact_request(ctx)
    marker, = parse_compact('{"notes":[]}', shown, prior)
    assert marker.refs == (next(reversed(shown)),)
    print("10k context ms P50/P95", sorted(samples)[9], sorted(samples)[18])


@pytest.mark.parametrize("campus", ["cognitive"], indirect=True)
async def test_stale_proposal_discards_private_state(campus):
    from app.domain.decisions import ActionProposal, PersonalNote
    sessions, rid, processor, _, _ = campus
    jobs = PostgresRuleJobStore(sessions)
    reader = PostgresRuleContextReader(sessions, llm_enabled=False)
    for e in await events(sessions, rid):
        await jobs.observe(e)
    claim = await jobs.claim()
    ctx = await reader.load(rid, claim.agent_id)
    assert await jobs.record_context(claim, ctx)
    proposal = ActionProposal(agent_id=claim.agent_id, source="model", action="WAIT", target=None,
        summary="短暂停留", duration_ms=30000,
        personal_notes=(PersonalNote(item_id="private", kind="goal", text="整理资料"),))
    assert await jobs.complete(claim, ctx, proposal)
    await processor.advance_time(rid, 180000)
    assert (await processor.process_next(rid)).status == ProcessStatus.REJECTED
    assert not (await reader.load(rid, claim.agent_id)).cognition.notes
    async with sessions() as session:
        assert "personal_notes" not in (await session.get(DecisionJob, claim.job_id)).result


@pytest.mark.parametrize("campus", ["cognitive_budget"], indirect=True)
async def test_concurrent_reservations_and_carryover(campus):
    import asyncio
    from app.infrastructure.postgres.budget import quota
    sessions, rid, processor, send, _ = campus
    jobs = PostgresRuleJobStore(sessions)
    for e in await events(sessions, rid):
        await jobs.observe(e)
    claims = [await jobs.claim(), await jobs.claim()]
    budget = PostgresBudgetCoordinator(sessions)

    async def reserve(claim):
        return await budget.reserve(rid, claim.job_id, attempt=1, provider="fake", model_name="fake",
                                    prompt_version="test")

    async with sessions.begin() as session:
        run = await session.get(Run, rid, with_for_update=True)
        run.model_requests_used = 999
        assert quota(run)[0] == 1000
    calls = [c for c in await asyncio.gather(*(reserve(c) for c in claims)) if c]
    assert len(calls) == 1
    await send(CommandKind.PAUSE)
    await send(CommandKind.RESUME)
    assert not await reserve(claims[0])
    await processor.advance_time(rid, 1440000)
    await budget.settle(calls[0], rid, request_status="succeeded", latency_ms=4, input_tokens=2, output_tokens=2)
    async with sessions() as session:
        run = await session.get(Run, rid)
        assert quota(run)[0] == 2000 and run.model_requests_used == 1000 and run.model_requests_reserved == 0


@pytest.mark.parametrize("campus", ["cognitive_pair"], indirect=True)
async def test_interrupted_intent_is_personal_and_not_a_promise(campus):
    from app.cognition.prompts import build_decision_request
    from app.infrastructure.postgres.workbench import PostgresWorkbenchQueries
    sessions, rid, processor, send, _ = campus
    reader = PostgresRuleContextReader(sessions, llm_enabled=True)
    a, b = (x.agent_id for x in (await PostgresWorkbenchQueries(sessions).state(rid)).agents)

    async def propose(actor, action, target=None, **kw):
        ctx = await reader.load(rid, actor)
        await send(CommandKind.PROPOSE_ACTION, dict(run_epoch=ctx.run_epoch,
            agent_plan_version=ctx.agent_plan_version, expires_at_sim_time_ms=60000,
            resource_revisions=[], proposal=dict(agent_id=actor, action=action, target=target,
            source="model", summary="自主选择", **kw)))

    await propose(a, "WAIT", duration_ms=90000, activity_kind="study", activity_description="绘制河流水位图")
    await processor.advance_time(rid, 3000)
    await propose(b, "TALK", a, message="想问一下借书手续", end_conversation=True)
    event = next(e for e in await events(sessions, rid) if e.type == "MessageDelivered")
    ctx = await reader.load(rid, a, trigger_event_id=event.event_id)
    assert ctx.cognition.interruption.content == "绘制河流水位图"
    assert "被中断" in "".join(ctx.cognition.feedback)
    assert not ctx.cognition.notes
    prompt = build_decision_request(ctx).prompt
    assert prompt.count("绘制河流水位图") == 1 and "想问一下借书手续" in prompt
    sender = await reader.load(rid, b)
    assert not sender.cognition.interruption
    for view, prefix in [(ctx, f"{sender.agent_name}对我说"), (sender, f"我对{ctx.agent_name}说")]:
        memory, = [m for m in view.retrieved_memories if m.source_event_id == event.event_id]
        assert memory.content == f"{prefix}：「想问一下借书手续」"
    assert event.payload["message"] == "想问一下借书手续"
    # Multi-turn history retains the TALK partner name and utterance snippet instead of generic placeholder.
    assert any("想问一下借书手续" in turn_text and ctx.agent_name in turn_text for _, turn_text in sender.cognition.turns)
    # Finish b's TALK action first, then completing a subsequent stationary WAIT retires the interruption banner.
    scheduler = PostgresSchedulerSource(sessions)
    await processor.advance_time(rid, 1500)
    for due in await scheduler.due_actions(rid):
        await scheduler.enqueue_completion(due)
        assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    await propose(a, "WAIT", duration_ms=10000, activity_kind="study", activity_description="继续绘制河流水位图")
    await processor.advance_time(rid, 10000)
    for due in await scheduler.due_actions(rid):
        await scheduler.enqueue_completion(due)
        assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    after_done = await reader.load(rid, a)
    assert after_done.cognition.interruption is None


@pytest.mark.parametrize("campus", ["cognitive"], indirect=True)
async def test_observation_notes_excluded_from_reflection_evidence(campus):
    from sqlalchemy import insert as sa_insert
    from app.infrastructure.postgres.models import Memory
    sessions, rid, _, send, _ = campus
    reader = PostgresRuleContextReader(sessions, llm_enabled=True)
    async with sessions() as session:
        aid = (await session.get(Run, rid)).config_snapshot["agents"][0]["agent_id"]
    await send(CommandKind.PUBLISH_NOTICE, dict(content="校园讲座通知", recipient_agent_ids=[aid]))
    ev = next(e for e in await events(sessions, rid) if e.type == "NoticePublished")
    async with sessions.begin() as session:
        await session.execute(sa_insert(Memory).values(
            memory_id=f"obs-{rid}", run_id=rid, agent_id=aid, source_event_id=ev.event_id,
            sim_time_ms=ev.sim_time_ms, importance=4, topics=["observation", "auditorium"],
            content="在当前区域看到环境便签：我的私人学习计划"))
    ctx = await reader.load(rid, aid)
    assert all("observation" not in m.topics for m in ctx.cognition.evidence)


@pytest.mark.parametrize("campus", ["cognitive_public"], indirect=True)
async def test_foreign_trigger_is_not_an_escape_hatch(campus):
    from app.infrastructure.postgres.workbench import PostgresWorkbenchQueries
    sessions, rid, _, send, _ = campus
    reader = PostgresRuleContextReader(sessions, llm_enabled=True)
    agents = {x.name:x.agent_id for x in (await PostgresWorkbenchQueries(sessions).state(rid)).agents}
    await send(CommandKind.PUBLISH_NOTICE, dict(content="单人暗号", recipient_agent_ids=[agents["陈宇"]]))
    event = next(e for e in await events(sessions, rid) if e.type == "NoticePublished")
    other = await reader.load(rid, agents["李沐"], trigger_event_id=event.event_id)
    assert "单人暗号" not in other.model_dump_json()
