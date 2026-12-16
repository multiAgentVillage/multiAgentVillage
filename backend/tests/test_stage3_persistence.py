"""Real PostgreSQL integration tests for Stage 3 (0005 embeddings, importance writeback, closed loop, budget)."""
import asyncio
import json
import os
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.simulation.command_processor import CommandProcessor, ProcessStatus
from app.cognition.decision_service import DecisionService
from app.cognition.rule_jobs import RuleJobWorker
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.cognition.memory import MemoryRetriever
from app.cognition.observers import CognitionObserver, RuleDecisionObserver
from app.cognition.perception import MEMORY_EVENTS
from app.config import Settings
from app.simulation.commands import CommandEnvelope
from app.experiments.configuration import default_v3_config
from app.simulation.events import EventType
from app.cognition.budget import PostgresBudgetCoordinator
from app.cognition.decision_reads import DecisionReadService
from app.experiments.store import build_experiment_service
from app.kernel.models import (
    AgentState, Base, DecisionJob, EventRecord, Memory, ModelCall, Run,
)
from app.cognition.observations_store import PostgresObservationStore
from app.simulation.repositories import (
    PostgresCommandInbox, PostgresReadService, PostgresTransactionalCommandWriter,
    PostgresUnitOfWork, RuntimeCommandCodec,
)
from app.cognition.rule_context_store import PostgresMemoryStore, PostgresRuleContextReader
from app.cognition.rule_jobs_store import DECISION_EVENTS, PostgresRuleJobStore
from app.simulation.runs_store import build_run_creation_service
from app.simulation.scheduler_store import PostgresSchedulerSource
from app.realtime.workbench_store import PostgresWorkbenchQueries
from app.cognition.model_provider import FakeEmbeddingGateway, FakeModelGateway
from app.platform.transport import EventHub
from app.cognition.model_gateway import EmbeddingRequest, EmbeddingResponse, ModelRequest, ModelResponse

if os.getenv("RUN_POSTGRES_TESTS") != "1":
    pytest.skip("requires RUN_POSTGRES_TESTS=1 and an independent migrated test DB", allow_module_level=True)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def stage3_sandbox():
    url = Settings().sqlalchemy_url
    if not url.database or "test" not in url.database.lower():
        pytest.fail("Stage 3 persistence tests require an independent test database containing 'test'")
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    prefix = f"v3-stage3-{uuid4().hex[:12]}"
    created_runs: list[str] = []
    created_exps: list[str] = []

    async def create_hybrid_run(*, max_model_requests: int = 100):
        exp_id = f"{prefix}-exp-{len(created_exps)}"
        run_id = f"{prefix}-run-{len(created_runs)}"
        cfg = default_v3_config("demo8_hybrid")
        cfg["budget"]["max_model_requests"] = max_model_requests
        created = await build_experiment_service(sessions).create(exp_id, f"Stage3-{len(created_exps)}", cfg)
        saved_cfg = created.experiment.config.to_dict()
        await build_run_creation_service(sessions).create(run_id, exp_id)
        created_exps.append(exp_id)
        created_runs.append(run_id)
        by_name = {agent["name"]: agent["agent_id"] for agent in saved_cfg["agents"]}
        return run_id, saved_cfg, by_name

    try:
        yield SimpleNamespace(
            sessions=sessions,
            create_hybrid_run=create_hybrid_run,
            inbox=PostgresCommandInbox(sessions),
            reads=PostgresReadService(sessions),
            queries=PostgresWorkbenchQueries(sessions, DecisionReadService(sessions)),
            processor=CommandProcessor(lambda: PostgresUnitOfWork(sessions), RuntimeCommandCodec()),
            source=PostgresSchedulerSource(sessions),
            budget=PostgresBudgetCoordinator(sessions),
            memory_store=PostgresMemoryStore(sessions),
        )
    finally:
        async with sessions() as session, session.begin():
            for table in reversed(Base.metadata.sorted_tables):
                if "run_id" in table.c and created_runs:
                    await session.execute(delete(table).where(table.c.run_id.in_(created_runs)))
                elif "experiment_id" in table.c and created_exps:
                    await session.execute(delete(table).where(table.c.experiment_id.in_(created_exps)))
        await engine.dispose()


async def _submit(sb, run_id: str, kind: str, payload: dict | None = None):
    env = CommandEnvelope(
        command_id=f"cmd-{uuid4().hex}",
        request_id=f"req-{uuid4().hex}",
        run_id=run_id,
        type=kind,
        payload=payload or {},
    )
    await sb.inbox.append(env)
    return await sb.processor.process_next(run_id)


async def _drain_commands(sb, run_id: str):
    while (await sb.processor.process_next(run_id)).status not in (ProcessStatus.IDLE, ProcessStatus.DEFERRED):
        pass


async def _dispatch_events(sb, run_id: str, hub: EventHub, cursor: int) -> int:
    events = await sb.reads.events_after(run_id, cursor, limit=200)
    for event in events:
        await hub.notify(event)
        cursor = event.seq
    return cursor


async def test_stage3_full_closed_loop_dialogue_redirect_importance_and_embeddings(stage3_sandbox):
    sb = stage3_sandbox
    run_id, _, by_name = await sb.create_hybrid_run(max_model_requests=50)
    chen_id = by_name["陈宇"]
    lin_id = by_name["林夏"]
    zhao_id = by_name["赵航"]

    def embed_handler(req: EmbeddingRequest) -> EmbeddingResponse:
        vectors = []
        for text in req.texts:
            if any(k in text for k in ("读书会", "研习隔间", "library-carrel", "文学")):
                vectors.append((0.95, 0.25, 0.0))
            elif any(k in text for k in ("摄影", "广场", "plaza-fountain")):
                vectors.append((0.0, 0.95, 0.25))
            else:
                vectors.append((0.2, 0.2, 0.9))
        return EmbeddingResponse(vectors=tuple(vectors), model=req.model)

    def llm_handler(req: ModelRequest) -> ModelResponse:
        prompt = req.prompt
        mem_ids = [token.split("[")[0] for token in prompt.split() if token.startswith("mem-")]
        first_mem = mem_ids[0] if mem_ids else None

        if f"【角色】陈宇 (agent_id={chen_id})" in prompt:
            if "【进行中的对话】" not in prompt and f"agent_id={lin_id}" in prompt and "我对林夏说" not in prompt:
                payload = {
                    "action": "TALK",
                    "target": lin_id,
                    "summary": "告诉林夏读书会改到静谧研习隔间",
                    "message": "林夏，今天读书会临时改到静谧研习隔间（library-carrel）了，别去活动室跑空啦！",
                    "end_conversation": False,
                    "emoji": "💬",
                    "memory_importance_updates": [{"memory_id": first_mem, "importance": 9}] if first_mem else [],
                }
            else:
                payload = {
                    "action": "MOVE",
                    "target": "library-carrel",
                    "summary": "前往静谧研习隔间准备读书会",
                    "emoji": "🚶",
                }
        elif f"【角色】林夏 (agent_id={lin_id})" in prompt:
            if "【进行中的对话】" in prompt:
                payload = {
                    "action": "TALK",
                    "target": chen_id,
                    "summary": "感谢陈宇通知并决定改道",
                    "message": "太好了，多亏你告诉我！那我就不去活动室了，马上改去静谧研习隔间。",
                    "end_conversation": True,
                    "emoji": "🙌",
                    "memory_importance_updates": [{"memory_id": first_mem, "importance": 10}] if first_mem else [],
                }
            elif "静谧研习隔间" in prompt and "陈宇对我说" in prompt:
                payload = {
                    "action": "MOVE",
                    "target": "library-carrel",
                    "summary": "收到陈宇消息后改道前往静谧研习隔间",
                    "emoji": "📚",
                }
            else:
                payload = {
                    "action": "WAIT",
                    "target": None,
                    "summary": "在书桌整理阅读笔记",
                    "activity_description": "翻看读书会书单",
                    "emoji": "📖",
                    "duration_ms": 12000,
                }
        else:
            payload = {
                "action": "WAIT",
                "target": None,
                "summary": "在当前位置停留",
                "activity_description": "整理手头资料",
                "emoji": "☕",
                "duration_ms": 20000,
            }
        return ModelResponse(text=json.dumps(payload, ensure_ascii=False), input_tokens=200, output_tokens=60)

    emb_gw = FakeEmbeddingGateway(handler=embed_handler)
    llm_gw = FakeModelGateway(handler=llm_handler)
    retriever = MemoryRetriever(
        embedding_gateway=emb_gw,
        embedding_enabled=True,
        embedding_model="test-embed-v1",
        save_embeddings=sb.memory_store.save_embeddings,
    )
    reader = PostgresRuleContextReader(sb.sessions, llm_enabled=True, memory_retriever=retriever)
    jobs = PostgresRuleJobStore(sb.sessions, lease_seconds=60, budget=sb.budget, command_writer_factory=lambda s: PostgresTransactionalCommandWriter(s))
    decisions = DecisionService(
        preferred=LLMDecisionStrategy(llm_gw),
        budget=sb.budget,
        importance_writer=sb.memory_store,
        max_retries=1,
        retry_backoff_seconds=0.0,
        model_name="fake-chat-v1",
    )
    worker = RuleJobWorker(jobs, reader, decisions, max_concurrency=6, reclaim_orphans=sb.budget.reclaim_orphans)

    hub = EventHub()
    mem_obs = CognitionObserver(PostgresObservationStore(sb.sessions))
    for k in MEMORY_EVENTS:
        hub.subscribe(k, mem_obs)
    job_obs = RuleDecisionObserver(jobs)
    for k in DECISION_EVENTS:
        hub.subscribe(k, job_obs)

    assert (await _submit(sb, run_id, "ValidateConfig")).status == ProcessStatus.APPLIED
    assert (await _submit(sb, run_id, "StartRun")).status == ProcessStatus.APPLIED
    cursor = await _dispatch_events(sb, run_id, hub, 0)

    # Step 1: RunStarted jobs execute concurrently -> chen-yu initiates TALK to lin-xia (Turn 1),
    # background agents zhao-hang & xu-an stay rule-based (0 LLM calls for them!)
    await worker.process_once(limit=16)
    await _drain_commands(sb, run_id)
    cursor = await _dispatch_events(sb, run_id, hub, cursor)

    # Advance 4000ms -> Turn 1 TALK finishes; lin-xia replies Turn 2 (end_conversation=True)
    await sb.processor.advance_time(run_id, 4000)
    for due in await sb.source.due_actions(run_id):
        await sb.source.enqueue_completion(due)
    await _drain_commands(sb, run_id)
    cursor = await _dispatch_events(sb, run_id, hub, cursor)

    await worker.process_once(limit=16)
    await _drain_commands(sb, run_id)
    cursor = await _dispatch_events(sb, run_id, hub, cursor)

    # Advance 4000ms -> Turn 2 TALK finishes (ActionCompleted) -> lin-xia wakes up and redirects MOVE to library-carrel!
    await sb.processor.advance_time(run_id, 4000)
    for due in await sb.source.due_actions(run_id):
        await sb.source.enqueue_completion(due)
    await _drain_commands(sb, run_id)
    cursor = await _dispatch_events(sb, run_id, hub, cursor)

    await worker.process_once(limit=16)
    await _drain_commands(sb, run_id)
    cursor = await _dispatch_events(sb, run_id, hub, cursor)

    all_events = await sb.reads.events_after(run_id, 0, limit=300)
    messages = [e for e in all_events if e.type == EventType.MESSAGE_DELIVERED]
    assert len(messages) >= 2
    assert messages[0].payload["from_agent_id"] == chen_id and messages[0].payload["to_agent_id"] == lin_id
    assert messages[1].payload["from_agent_id"] == lin_id and messages[1].payload["end_conversation"] is True

    lin_moves = [
        e for e in all_events
        if e.type == EventType.ACTION_STARTED
        and e.payload.get("agent_id") == lin_id
        and e.payload.get("type") == "MOVE"
    ]
    assert any(e.payload.get("to_location_id") == "library-carrel" for e in lin_moves)

    # Verify personalized importance write-back + embedding persistence + Workbench MemoryView.importance
    async with sb.sessions() as session:
        lin_mems = (await session.scalars(select(Memory).where(Memory.run_id == run_id, Memory.agent_id == lin_id))).all()
        assert any(m.importance == 10 for m in lin_mems)
        assert any(m.embedding is not None and m.embedding_model == "test-embed-v1" for m in lin_mems)
        calls = (await session.scalars(select(ModelCall).where(ModelCall.run_id == run_id))).all()
        assert len(calls) > 0 and all(c.request_status == "succeeded" for c in calls)
        run_row = await session.get(Run, run_id)
        assert run_row.model_requests_used == len(calls) and run_row.model_requests_reserved == 0

    lin_detail = await sb.queries.agent(run_id, lin_id)
    assert any(m.importance == 10 for m in lin_detail.memories)

    # Verify background agent zhao-hang ran rule on StartRun, then escalates to LLM on targeted NoticePublished!
    zhao_decisions = [
        e for e in all_events
        if e.type == EventType.DECISION_RECORDED and e.payload.get("agent_id") == zhao_id
    ]
    assert zhao_decisions and all(e.payload["source"] == "rule" for e in zhao_decisions)

    assert (await _submit(sb, run_id, "PublishNotice", {
        "content": "请赵航前往实验室确认设备状态",
        "recipient_agent_ids": [zhao_id],
    })).status == ProcessStatus.APPLIED
    cursor = await _dispatch_events(sb, run_id, hub, cursor)
    await worker.process_once(limit=8)
    await _drain_commands(sb, run_id)
    new_events = await sb.reads.events_after(run_id, cursor, limit=100)
    assert any(
        e.type == EventType.DECISION_RECORDED
        and e.payload.get("agent_id") == zhao_id
        and e.payload.get("source") == "model"
        for e in new_events
    )


async def test_stage3_concurrent_budget_atomicity_and_orphan_lease_reclaim(stage3_sandbox):
    sb = stage3_sandbox
    run_id, _, _ = await sb.create_hybrid_run(max_model_requests=3)

    assert (await _submit(sb, run_id, "ValidateConfig")).status == ProcessStatus.APPLIED
    assert (await _submit(sb, run_id, "StartRun")).status == ProcessStatus.APPLIED

    events = await sb.reads.events_after(run_id, 0, limit=50)
    start_evt = next(e for e in events if e.type == EventType.RUN_STARTED)
    jobs = PostgresRuleJobStore(sb.sessions, lease_seconds=60, budget=sb.budget, command_writer_factory=lambda s: PostgresTransactionalCommandWriter(s))
    await jobs.observe(start_evt)

    # Claim all 8 jobs concurrently; reserve budget from all 8 simultaneously -> strictly 3 succeed!
    claims = []
    for _ in range(8):
        c = await jobs.claim()
        assert c is not None
        claims.append(c)

    reserved_ids = await asyncio.gather(*(
        sb.budget.reserve(
            run_id, c.job_id, attempt=1, provider="openai_compatible",
            model_name="deepseek-chat", prompt_version="campus-v3-unified-1",
        )
        for c in claims
    ))
    succeeded_reservations = [(c, cid) for c, cid in zip(claims, reserved_ids) if cid is not None]
    assert len(succeeded_reservations) == 3

    async with sb.sessions() as session:
        run_row = await session.get(Run, run_id)
        assert run_row.model_requests_reserved == 3 and run_row.model_requests_used == 0

    # Settle 2 normally, leave 1 orphaned by expiring its job lease -> claim() reclaims orphan and releases reserved!
    for _, cid in succeeded_reservations[:2]:
        assert await sb.budget.settle(
            cid, run_id, request_status="succeeded", latency_ms=120, input_tokens=50, output_tokens=20,
        )
    orphan_claim, orphan_cid = succeeded_reservations[2]
    async with sb.sessions.begin() as session:
        await session.execute(
            update(DecisionJob)
            .where(DecisionJob.job_id == orphan_claim.job_id)
            .values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=10))
        )

    # claim() detects expired lease, retries job, and reclaims orphan reservation
    await jobs.claim()
    async with sb.sessions() as session:
        run_row = await session.get(Run, run_id)
        assert run_row.model_requests_used == 2
        assert run_row.model_requests_reserved == 0
        orphan_call = await session.get(ModelCall, orphan_cid)
        assert orphan_call.request_status == "cancelled"
        assert orphan_call.error_code == "lease_reclaimed"


async def test_stage3_blocker1_wake_due_wakes_stationary_wait_skips_talk_and_settles_past_due(stage3_sandbox):
    sb = stage3_sandbox
    run_id, _, by_name = await sb.create_hybrid_run(max_model_requests=20)
    lin_id = by_name["林夏"]
    chen_id = by_name["陈宇"]

    assert (await _submit(sb, run_id, "ValidateConfig")).status == ProcessStatus.APPLIED
    assert (await _submit(sb, run_id, "StartRun")).status == ProcessStatus.APPLIED

    # At t=0, Lin Xia starts a 30s timed WAIT (covering her 15000ms schedule to activity-table)
    res_wait1 = await _submit(sb, run_id, "ProposeAction", {
        "run_epoch": 0,
        "agent_plan_version": 0,
        "resource_revisions": [],
        "proposal": {
            "agent_id": lin_id,
            "action": "WAIT",
            "target": None,
            "source": "model",
            "summary": "整理读书会笔记",
            "activity_description": "在图书馆整理笔记",
            "duration_ms": 30000,
        },
        "expires_at_sim_time_ms": 60000,
        "schedule_id": None,
    })
    assert res_wait1.status == ProcessStatus.APPLIED

    jobs = PostgresRuleJobStore(sb.sessions, lease_seconds=60, budget=sb.budget, command_writer_factory=lambda s: PostgresTransactionalCommandWriter(s))
    # Stage 3.5: advancing past 15000ms while Lin Xia is in timed WAIT MUST wake her via ScheduleDue!
    await sb.processor.advance_time(run_id, 20000)
    assert await jobs.wake_due() == 1
    claim = await jobs.claim()
    assert claim is not None and claim.agent_id == lin_id and claim.source_event_type == "ScheduleDue"

    # Context exposes her ongoing WAIT and clear Chinese ScheduleDue trigger summary
    reader = PostgresRuleContextReader(sb.sessions, llm_enabled=True)
    ctx = await reader.load(
        run_id, lin_id,
        trigger_event_id=claim.source_event_id,
        trigger_event_type=claim.source_event_type,
    )
    assert ctx.ongoing_action is not None and ctx.ongoing_action.type == "WAIT"
    assert ctx.trigger_summary and "计划日程已到点" in ctx.trigger_summary

    # Model chooses to continue/replace WAIT mid-action without actor_busy -> settles past-due 15000ms schedule!
    res_wait2 = await _submit(sb, run_id, "ProposeAction", {
        "run_epoch": 0,
        "agent_plan_version": ctx.agent_plan_version,
        "resource_revisions": [],
        "proposal": {
            "agent_id": lin_id,
            "action": "WAIT",
            "target": None,
            "source": "model",
            "summary": "继续留在图书馆看书",
            "activity_description": "阅读书单",
            "duration_ms": 20000,
        },
        "expires_at_sim_time_ms": 90000,
        "schedule_id": None,
    })
    assert res_wait2.status == ProcessStatus.APPLIED

    # Past-due 15000ms schedule must be settled in superseded_schedule_ids and next_evaluation cleared -> no second wake!
    async with sb.sessions() as session:
        lin_after = await session.get(AgentState, (run_id, lin_id))
        assert lin_after.plan["next_evaluation_at_sim_time_ms"] is None
        assert len(lin_after.plan.get("superseded_schedule_ids", [])) == 1
    assert await jobs.wake_due() == 0

    # Meanwhile, an agent in TALK / active_conversation MUST still be skipped by wake_due()!
    talk_res = await _submit(sb, run_id, "ProposeAction", {
        "run_epoch": 0,
        "agent_plan_version": 0,
        "resource_revisions": [],
        "proposal": {
            "agent_id": chen_id,
            "action": "TALK",
            "target": lin_id,
            "source": "model",
            "summary": "和林夏聊读书会",
            "message": "林夏，读书会改去隔间了！",
            "end_conversation": False,
        },
        "expires_at_sim_time_ms": 90000,
    })
    assert talk_res.status == ProcessStatus.APPLIED
    # Advance to Chen Yu's 90000ms schedule? Even if a due schedule existed during TALK, TALK is excluded.
    async with sb.sessions.begin() as session:
        chen_row = await session.get(AgentState, (run_id, chen_id))
        chen_row.plan = {**chen_row.plan, "next_evaluation_at_sim_time_ms": 20000}
    assert await jobs.wake_due() == 0


async def test_stage3_blocker2_partner_speaking_blocks_claim_and_stale_observed_cancelled(stage3_sandbox):
    sb = stage3_sandbox
    run_id, _, by_name = await sb.create_hybrid_run(max_model_requests=20)
    chen_id = by_name["陈宇"]
    lin_id = by_name["林夏"]
    zhou_id = by_name["周宁"]

    assert (await _submit(sb, run_id, "ValidateConfig")).status == ProcessStatus.APPLIED
    assert (await _submit(sb, run_id, "StartRun")).status == ProcessStatus.APPLIED

    jobs = PostgresRuleJobStore(sb.sessions, lease_seconds=60, budget=sb.budget, command_writer_factory=lambda s: PostgresTransactionalCommandWriter(s))

    # 1. Partner speaking guard: Chen Yu starts Turn 1 TALK to Lin Xia (0..4000ms)
    talk_res = await _submit(sb, run_id, "ProposeAction", {
        "run_epoch": 0,
        "agent_plan_version": 0,
        "resource_revisions": [],
        "proposal": {
            "agent_id": chen_id,
            "action": "TALK",
            "target": lin_id,
            "source": "model",
            "summary": "告知改址",
            "message": "林夏，读书会改到静谧研习隔间了！",
            "end_conversation": False,
        },
        "expires_at_sim_time_ms": 60000,
    })
    assert talk_res.status == ProcessStatus.APPLIED

    events = await sb.reads.events_after(run_id, 0, limit=100)
    msg_evt = next(e for e in events if e.type == EventType.MESSAGE_DELIVERED)
    assert await jobs.observe(msg_evt) is True

    # While Chen Yu is STILL speaking to Lin Xia (t=1000ms), Lin Xia's reply job MUST NOT be claimed!
    await sb.processor.advance_time(run_id, 1000)
    assert await jobs.claim() is None

    # After Chen Yu finishes Turn 1 TALK (t=4000ms), Lin Xia's job IS claimed immediately and MOVE succeeds!
    await sb.processor.advance_time(run_id, 3000)
    for due in await sb.source.due_actions(run_id):
        await sb.source.enqueue_completion(due)
    await _drain_commands(sb, run_id)

    lin_claim = await jobs.claim()
    assert lin_claim is not None and lin_claim.agent_id == lin_id

    # 2. Stale pending AgentObserved guard: put Zhou Ning into active WAIT, enqueue a pending AgentObserved job,
    #    verify claim() cancels it cleanly without running LLM or marking RuleStatus degraded!
    wait_res = await _submit(sb, run_id, "ProposeAction", {
        "run_epoch": 0,
        "agent_plan_version": 0,
        "resource_revisions": [],
        "proposal": {
            "agent_id": zhou_id,
            "action": "WAIT",
            "target": None,
            "source": "model",
            "summary": "整理物资",
            "activity_description": "清点讲义",
            "duration_ms": 20000,
        },
        "expires_at_sim_time_ms": 60000,
    })
    assert wait_res.status == ProcessStatus.APPLIED

    # Simulate a race where an AgentObserved job was promoted just before WAIT committed
    async with sb.sessions.begin() as session:
        src_evt = (await session.scalars(
            select(EventRecord).where(EventRecord.run_id == run_id).order_by(EventRecord.seq.desc()).limit(1)
        )).one()
        stale_job_id = f"job-stale-{uuid4().hex[:8]}"
        session.add(DecisionJob(
            job_id=stale_job_id,
            task_key=f"stale-obs:{stale_job_id}",
            run_id=run_id,
            agent_id=zhou_id,
            source_event_id=src_evt.event_id,
            status="pending",
            run_epoch=0,
            agent_plan_version=1,
            context_event_seq=src_evt.seq,
            input_context={"source_event_seq": src_evt.seq, "source_event_type": "AgentObserved"},
        ))

    # claim() must cancel stale_job_id instead of returning it!
    claimed_after = await jobs.claim()
    assert claimed_after is None
    async with sb.sessions() as session:
        stale_row = await session.get(DecisionJob, stale_job_id)
        assert stale_row.status == "cancelled"
        assert stale_row.error_code == "stale_observation"

    rule_status = await sb.queries.decisions.run_status(run_id)
    assert rule_status.status == "ok" and rule_status.failed_jobs == 0


async def test_stage35_two_stage_planning_realtime_updates_and_workbench_schedule_view(stage3_sandbox):
    sb = stage3_sandbox
    run_id, _, by_name = await sb.create_hybrid_run(max_model_requests=60)
    zhou_id = by_name["周宁"]
    zhao_id = by_name["赵航"]

    def llm_handler(req: ModelRequest) -> ModelResponse:
        if "schedule_items" in (req.system_prompt or ""):
            return ModelResponse(text=json.dumps({
                "schedule_items": [
                    {"after_seconds": 30, "target_location_id": "library-carrel", "description": "前往研习隔间核对读书会场地", "priority": "high"},
                    {"after_seconds": 90, "target_location_id": "plaza-fountain", "description": "去中心广场休息", "priority": "low"},
                ]
            }, ensure_ascii=False), input_tokens=150, output_tokens=70)
        if f"agent_id={zhou_id}" in req.prompt and "计划日程已到点" in req.prompt:
            return ModelResponse(text=json.dumps({
                "action": "MOVE",
                "target": "library-carrel",
                "summary": "日程已到点，前往静谧研习隔间",
                "schedule_updates": [
                    {"op": "add", "after_seconds": 120, "target_location_id": "cafeteria-table-1", "description": "读书会后去食堂吃午饭", "priority": "normal"},
                ],
            }, ensure_ascii=False), input_tokens=180, output_tokens=60)
        return ModelResponse(text=json.dumps({
            "action": "WAIT", "target": None, "summary": "先整理手头工作",
            "activity_description": "整理社团物资", "duration_ms": 60000,
        }, ensure_ascii=False), input_tokens=160, output_tokens=45)

    llm_gw = FakeModelGateway(handler=llm_handler)
    reader = PostgresRuleContextReader(sb.sessions, llm_enabled=True)
    jobs = PostgresRuleJobStore(sb.sessions, lease_seconds=60, budget=sb.budget, command_writer_factory=lambda s: PostgresTransactionalCommandWriter(s))
    decisions = DecisionService(
        preferred=LLMDecisionStrategy(llm_gw),
        budget=sb.budget,
        importance_writer=sb.memory_store,
        max_retries=0,
        retry_backoff_seconds=0.0,
        model_name="fake-chat-s35",
    )
    worker = RuleJobWorker(jobs, reader, decisions, max_concurrency=6, reclaim_orphans=sb.budget.reclaim_orphans)

    hub = EventHub()
    mem_obs = CognitionObserver(PostgresObservationStore(sb.sessions))
    for k in MEMORY_EVENTS:
        hub.subscribe(k, mem_obs)
    job_obs = RuleDecisionObserver(jobs)
    for k in DECISION_EVENTS:
        hub.subscribe(k, job_obs)

    assert (await _submit(sb, run_id, "ValidateConfig")).status == ProcessStatus.APPLIED
    assert (await _submit(sb, run_id, "StartRun")).status == ProcessStatus.APPLIED
    cursor = await _dispatch_events(sb, run_id, hub, 0)

    # StartRun: zhou-ning (empty initial schedule) runs Stage 1 plan + Stage 2 WAIT atomically!
    await worker.process_once(limit=16)
    await _drain_commands(sb, run_id)
    cursor = await _dispatch_events(sb, run_id, hub, cursor)

    # Workbench AgentDetail exposes dynamic_schedule and AgentView.current_goal matches first planned target
    zhou_detail = await sb.queries.agent(run_id, zhou_id)
    assert len(zhou_detail.schedule) == 2
    assert zhou_detail.schedule[0].target_location_id == "library-carrel"
    assert zhou_detail.schedule[0].priority == "high"
    assert zhou_detail.schedule[0].description == "前往研习隔间核对读书会场地"
    assert zhou_detail.current_goal == "library-carrel"

    # Background agent zhao-hang stayed on static schedule (zero dynamic_schedule)
    async with sb.sessions() as session:
        zhao_row = await session.get(AgentState, (run_id, zhao_id))
        assert "dynamic_schedule" not in zhao_row.plan

    # Advance 30s (still mid-60s WAIT!) -> wake_due wakes zhou-ning -> moves to library-carrel & adds lunch schedule!
    await sb.processor.advance_time(run_id, 30000)
    await worker.process_once(limit=16)
    await _drain_commands(sb, run_id)
    zhou_after = await sb.queries.agent(run_id, zhou_id)
    assert zhou_after.action is not None and zhou_after.action.to_location_id == "library-carrel"
    assert any(item.target_location_id == "cafeteria-table-1" for item in zhou_after.schedule)


async def test_stage35_all_three_conversation_end_paths_wake_equally_in_postgres(stage3_sandbox):
    sb = stage3_sandbox
    run_id, _, by_name = await sb.create_hybrid_run(max_model_requests=60)
    chen_id = by_name["陈宇"]
    lin_id = by_name["林夏"]
    li_id = by_name["李沐"]
    wang_id = by_name["王悦"]

    jobs = PostgresRuleJobStore(sb.sessions, lease_seconds=60, budget=sb.budget, command_writer_factory=lambda s: PostgresTransactionalCommandWriter(s))
    hub = EventHub()
    job_obs = RuleDecisionObserver(jobs)
    for k in DECISION_EVENTS:
        hub.subscribe(k, job_obs)

    assert (await _submit(sb, run_id, "ValidateConfig")).status == ProcessStatus.APPLIED
    assert (await _submit(sb, run_id, "StartRun")).status == ProcessStatus.APPLIED
    # Drain StartRun event cursor without queueing StartRun jobs so we isolate conversation-end wakeups cleanly
    init_events = await sb.reads.events_after(run_id, 0, limit=50)
    cursor = init_events[-1].seq

    # --- Path 1: end_conversation=True wakes BOTH speaker (chen) and listener (lin) ---
    assert (await _submit(sb, run_id, "ProposeAction", {
        "run_epoch": 0, "agent_plan_version": 0, "resource_revisions": [],
        "proposal": {
            "agent_id": chen_id, "action": "TALK", "target": lin_id, "source": "model",
            "summary": "通知改址并道别", "message": "林夏，读书会改去隔间了，一会儿见！",
            "end_conversation": True,
        },
        "expires_at_sim_time_ms": 60000,
    })).status == ProcessStatus.APPLIED
    await sb.processor.advance_time(run_id, 4000)
    for due in await sb.source.due_actions(run_id):
        await sb.source.enqueue_completion(due)
    await _drain_commands(sb, run_id)
    cursor = await _dispatch_events(sb, run_id, hub, cursor)

    woken_p1 = set()
    while (c := await jobs.claim()) is not None:
        woken_p1.add((c.agent_id, c.source_event_type))
    assert (chen_id, "ActionCompleted") in woken_p1
    assert (lin_id, "ActionCompleted") in woken_p1

    # Clear earlier running jobs (including any Path 1 AgentObserved jobs on li/wang) before testing Path 2
    async with sb.sessions.begin() as session:
        await session.execute(
            update(DecisionJob)
            .where(DecisionJob.run_id == run_id, DecisionJob.status.in_(("pending", "running")))
            .values(status="completed")
        )

    # --- Path 2: responder MOVE in inter-turn gap wakes left-behind speaker (li) ---
    assert (await _submit(sb, run_id, "ProposeAction", {
        "run_epoch": 0, "agent_plan_version": 0, "resource_revisions": [],
        "proposal": {
            "agent_id": li_id, "action": "TALK", "target": wang_id, "source": "model",
            "summary": "询问摄影活动", "message": "王悦，广场活动几点开始呀？",
            "end_conversation": False,
        },
        "expires_at_sim_time_ms": 60000,
    })).status == ProcessStatus.APPLIED
    await sb.processor.advance_time(run_id, 4000)
    for due in await sb.source.due_actions(run_id):
        await sb.source.enqueue_completion(due)
    await _drain_commands(sb, run_id)
    # Skip MessageDelivered wakeup; directly have responder wang-yue MOVE away in inter-turn gap
    mid_events = await sb.reads.events_after(run_id, cursor, limit=100)
    cursor = mid_events[-1].seq
    async with sb.sessions() as session:
        wang_row = await session.get(AgentState, (run_id, wang_id))
        plaza_rev = (await session.execute(
            select(AgentState.plan_version).where(AgentState.run_id == run_id, AgentState.agent_id == wang_id)
        )).scalar_one()
        assert wang_row is not None and plaza_rev == wang_row.plan_version
    assert (await _submit(sb, run_id, "ProposeAction", {
        "run_epoch": 0, "agent_plan_version": wang_row.plan_version,
        "resource_revisions": [["plaza-fountain", 0]],
        "proposal": {
            "agent_id": wang_id, "action": "MOVE", "target": "plaza-fountain", "source": "model",
            "summary": "直接出发去广场",
        },
        "expires_at_sim_time_ms": 80000,
    })).status == ProcessStatus.APPLIED
    cursor = await _dispatch_events(sb, run_id, hub, cursor)
    c_p2 = await jobs.claim()
    assert c_p2 is not None and c_p2.agent_id == li_id and c_p2.source_event_type == "ActionInterrupted"

    # --- Path 3: 25s lease timeout wakes BOTH idle participants ---
    # Cancel earlier running jobs for chen/lin first so uq_decision_jobs_unfinished_agent is clear
    async with sb.sessions.begin() as session:
        await session.execute(
            update(DecisionJob)
            .where(DecisionJob.run_id == run_id, DecisionJob.status.in_(("pending", "running")))
            .values(status="completed")
        )
    async with sb.sessions() as session:
        chen_ver = (await session.get(AgentState, (run_id, chen_id))).plan_version
    assert (await _submit(sb, run_id, "ProposeAction", {
        "run_epoch": 0, "agent_plan_version": chen_ver, "resource_revisions": [],
        "proposal": {
            "agent_id": chen_id, "action": "TALK", "target": lin_id, "source": "model",
            "summary": "再次确认", "message": "对了，讲义带了吗？",
            "end_conversation": False,
        },
        "expires_at_sim_time_ms": 90000,
    })).status == ProcessStatus.APPLIED
    await sb.processor.advance_time(run_id, 4000)
    for due in await sb.source.due_actions(run_id):
        await sb.source.enqueue_completion(due)
    await _drain_commands(sb, run_id)
    pre_timeout = await sb.reads.events_after(run_id, cursor, limit=100)
    cursor = pre_timeout[-1].seq

    # Advance past 25s reply grace -> ActionInterrupted(conversation_timeout) committed & wakes BOTH chen & lin!
    await sb.processor.advance_time(run_id, 25000)
    cursor = await _dispatch_events(sb, run_id, hub, cursor)
    woken_p3 = set()
    while (c := await jobs.claim()) is not None:
        woken_p3.add((c.agent_id, c.source_event_type))
    assert (chen_id, "ActionInterrupted") in woken_p3
    assert (lin_id, "ActionInterrupted") in woken_p3
