"""Real PostgreSQL (+ optional Redis) integration tests for Stage 4 (5B): dirty-write SQL count,
25-agent broadcast vs targeted notice isolation, DISTINCT ON DecisionReadService, and /metrics aggregation."""
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from redis.asyncio import Redis
from sqlalchemy import delete, event as sa_event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.application.command_processor import CommandProcessor, ProcessStatus
from app.application.decision_service import DecisionService
from app.application.rule_jobs import RuleJobWorker
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.cognition.memory import MemoryRetriever
from app.cognition.observers import CognitionObserver, RuleDecisionObserver
from app.cognition.perception import MEMORY_EVENTS
from app.config import Settings
from app.domain.commands import CommandEnvelope
from app.domain.configuration import default_v3_config
from app.domain.events import EventType
from app.infrastructure.postgres.budget import PostgresBudgetCoordinator
from app.infrastructure.postgres.decision_reads import DecisionReadService
from app.infrastructure.postgres.experiments import build_experiment_service
from app.infrastructure.postgres.models import Base, DecisionJob, Memory, ModelCall, Run
from app.infrastructure.postgres.observations import PostgresObservationStore
from app.infrastructure.postgres.repositories import (
    PostgresCommandInbox, PostgresReadService, PostgresUnitOfWork, RuntimeCommandCodec,
)
from app.infrastructure.postgres.rule_context import PostgresMemoryStore, PostgresRuleContextReader
from app.infrastructure.postgres.rule_jobs import DECISION_EVENTS, PostgresRuleJobStore
from app.infrastructure.postgres.runs import build_run_creation_service
from app.infrastructure.postgres.workbench import PostgresWorkbenchQueries
from app.infrastructure.providers.model import FakeModelGateway
from app.infrastructure.redis.transport import EventHub
from app.ports.model_gateway import ModelRequest, ModelResponse

if os.getenv("RUN_POSTGRES_TESTS") != "1":
    pytest.skip("requires RUN_POSTGRES_TESTS=1 and an independent migrated test DB", allow_module_level=True)

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def stage4_sandbox():
    settings = Settings()
    url = settings.sqlalchemy_url
    if not url.database or "test" not in url.database.lower():
        pytest.fail("Stage 4 persistence tests require an independent test database containing 'test'")
    engine = create_async_engine(url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis_client = None
    if os.getenv("RUN_REDIS_TESTS") == "1":
        redis_client = Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=True)

    prefix = f"v3-stage4-{uuid4().hex[:10]}"
    created_runs: list[str] = []
    created_exps: list[str] = []

    async def create_town25_run(*, max_model_requests: int = 1200, simulation_mode: str = "hybrid"):
        exp_id = f"{prefix}-exp-{len(created_exps)}"
        run_id = f"{prefix}-run-{len(created_runs)}"
        cfg = default_v3_config("town25")
        cfg["simulation_mode"] = simulation_mode
        cfg["budget"]["max_model_requests"] = max_model_requests
        created = await build_experiment_service(sessions).create(exp_id, f"Stage4-{len(created_exps)}", cfg)
        saved_cfg = created.experiment.config.to_dict()
        await build_run_creation_service(sessions).create(run_id, exp_id)
        created_exps.append(exp_id)
        created_runs.append(run_id)
        by_name = {agent["name"]: agent["agent_id"] for agent in saved_cfg["agents"]}
        return run_id, saved_cfg, by_name

    try:
        yield SimpleNamespace(
            engine=engine,
            sessions=sessions,
            redis=redis_client,
            create_town25_run=create_town25_run,
            inbox=PostgresCommandInbox(sessions),
            reads=PostgresReadService(sessions),
            decisions_read=DecisionReadService(sessions),
            queries=PostgresWorkbenchQueries(
                sessions,
                DecisionReadService(sessions),
                redis=redis_client,
                event_stream=settings.event_stream,
            ),
            processor=CommandProcessor(lambda: PostgresUnitOfWork(sessions), RuntimeCommandCodec()),
            budget=PostgresBudgetCoordinator(sessions),
            memory_store=PostgresMemoryStore(sessions),
        )
    finally:
        if redis_client is not None:
            await redis_client.aclose()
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


async def _drain(sb, run_id: str):
    while (await sb.processor.process_next(run_id)).status not in (ProcessStatus.IDLE, ProcessStatus.DEFERRED):
        pass


async def _dispatch(sb, run_id: str, hub: EventHub, cursor: int) -> int:
    events = await sb.reads.events_after(run_id, cursor, limit=500)
    for ev in events:
        await hub.notify(ev)
        cursor = ev.seq
    return cursor


async def test_stage4_dirty_write_updates_only_moving_agents_on_25_agent_tick(stage4_sandbox):
    sb = stage4_sandbox
    run_id, _, by_name = await sb.create_town25_run(simulation_mode="rule")
    assert (await _submit(sb, run_id, "ValidateConfig")).status == ProcessStatus.APPLIED
    assert (await _submit(sb, run_id, "StartRun")).status == ProcessStatus.APPLIED

    statements: list[str] = []

    def _capture(_conn, _cursor, statement, _params, _ctx, _execmany):
        statements.append(statement)

    sa_event.listen(sb.engine.sync_engine, "before_cursor_execute", _capture)
    try:
        # 0 moving agents -> 0 UPDATE agent_states, 0 UPDATE location_states, 0 RunStarted check
        statements.clear()
        assert await sb.processor.advance_time(run_id, 250)
        agent_updates = [s for s in statements if "UPDATE agent_states" in s]
        loc_updates = [s for s in statements if "UPDATE location_states" in s]
        assert len(agent_updates) == 0
        assert len(loc_updates) == 0

        # Start MOVE for 3 out of 25 agents
        for aid, target in (
            (by_name["陈宇"], "library-carrel"),
            (by_name["周宁"], "seminar-table"),
            (by_name["赵航"], "library-stacks"),
        ):
            res = await _submit(sb, run_id, "ProposeAction", {
                "run_epoch": 0,
                "agent_plan_version": 0,
                "resource_revisions": [[target, 0]],
                "proposal": {
                    "agent_id": aid,
                    "action": "MOVE",
                    "target": target,
                    "source": "model",
                    "summary": "测试脏写移动",
                },
                "expires_at_sim_time_ms": 60000,
            })
            assert res.status == ProcessStatus.APPLIED

        # Next 250ms tick MUST update at most those 3 moving agents (never all 25!)
        statements.clear()
        assert await sb.processor.advance_time(run_id, 250)
        agent_updates = [s for s in statements if "UPDATE agent_states" in s]
        loc_updates = [s for s in statements if "UPDATE location_states" in s]
        assert 1 <= len(agent_updates) <= 3
        assert len(loc_updates) == 0
    finally:
        sa_event.remove(sb.engine.sync_engine, "before_cursor_execute", _capture)


async def test_stage4_town25_broadcast_vs_targeted_and_metrics_with_fallback(stage4_sandbox):
    sb = stage4_sandbox
    run_id, cfg, by_name = await sb.create_town25_run(max_model_requests=10, simulation_mode="hybrid")
    zhao_id = by_name["赵航"]
    bg_ids = {a["agent_id"] for a in cfg["agents"] if a["tier"] == "background"}
    assert len(bg_ids) == 17

    llm_called_agents: list[str] = []

    def llm_handler(req: ModelRequest) -> ModelResponse:
        for agent in cfg["agents"]:
            if f"(agent_id={agent['agent_id']})" in req.prompt:
                llm_called_agents.append(agent["agent_id"])
                break
        if "日程规划" in req.prompt or "schedule_items" in req.prompt:
            return ModelResponse(
                text='{"schedule_items":[]}',
                input_tokens=60,
                output_tokens=15,
                model_name="stub-chat",
                latency_ms=35,
            )
        return ModelResponse(
            text='{"action":"WAIT","target":null,"summary":"收到通知并记录","duration_ms":20000,"emoji":"📝"}',
            input_tokens=120,
            output_tokens=40,
            model_name="stub-chat",
            latency_ms=45,
        )

    hub = EventHub()
    mem_obs = CognitionObserver(PostgresObservationStore(sb.sessions))
    for kind in MEMORY_EVENTS:
        hub.subscribe(kind, mem_obs)
    job_store = PostgresRuleJobStore(sb.sessions, lease_seconds=60, budget=sb.budget)
    dec_obs = RuleDecisionObserver(job_store)
    for kind in DECISION_EVENTS:
        hub.subscribe(kind, dec_obs)

    reader = PostgresRuleContextReader(
        sb.sessions,
        llm_enabled=True,
        memory_retriever=MemoryRetriever(embedding_enabled=False),
    )
    decisions = DecisionService(
        preferred=LLMDecisionStrategy(gateway=FakeModelGateway(handler=llm_handler)),
        budget=sb.budget,
        importance_writer=sb.memory_store,
        max_retries=0,
        llm_max_concurrency=8,
    )
    worker = RuleJobWorker(job_store, reader, decisions, max_concurrency=16)

    assert (await _submit(sb, run_id, "ValidateConfig")).status == ProcessStatus.APPLIED
    assert (await _submit(sb, run_id, "StartRun")).status == ProcessStatus.APPLIED
    cursor = await _dispatch(sb, run_id, hub, 0)

    # StartRun triggers 8 core (max_model_requests=10 -> some core calls + batch plans exhaust budget quickly)
    # First test with plenty of budget on a separate run? Let's directly verify broadcast first before exhausting!
    # Process 1 batch with limit=25 so StartRun completes (8 core use <=10 calls, 17 bg use 0 LLM calls)
    await worker.process_once(limit=25)
    await _drain(sb, run_id)
    cursor = await _dispatch(sb, run_id, hub, cursor)

    # Zero background agents called LLM on StartRun!
    assert not (set(llm_called_agents) & bg_ids)

    # Top up budget so broadcast & targeted notices have plenty of budget headroom
    async with sb.sessions.begin() as session:
        run_row = await session.get(Run, run_id)
        run_row.max_model_requests = 40

    # 1. Broadcast notice -> ALL 25 agents get memory, ONLY core agents get DecisionJob, 0 background LLM calls!
    llm_called_agents.clear()
    assert (await _submit(sb, run_id, "PublishNotice", {
        "content": "全体校园广播：今日图书馆延长开放至22点",
        "recipient_agent_ids": [],
    })).status == ProcessStatus.APPLIED
    cursor = await _dispatch(sb, run_id, hub, cursor)

    # Verify all 25 agents persisted the broadcast notice in memories
    async with sb.sessions() as session:
        bcast_mems = (await session.scalars(
            select(Memory.agent_id).where(
                Memory.run_id == run_id,
                Memory.content == "全体校园广播：今日图书馆延长开放至22点",
            )
        )).all()
        assert len(set(bcast_mems)) == 25

        # Pending jobs created for this broadcast belong strictly to core agents (0 background!)
        pending_bg_jobs = (await session.scalars(
            select(DecisionJob.agent_id).where(
                DecisionJob.run_id == run_id,
                DecisionJob.status == "pending",
                DecisionJob.agent_id.in_(bg_ids),
            )
        )).all()
        assert pending_bg_jobs == []

    await worker.process_once(limit=25)
    await _drain(sb, run_id)
    cursor = await _dispatch(sb, run_id, hub, cursor)
    assert not (set(llm_called_agents) & bg_ids)

    # 2. Targeted notice to background agent zhao-hang -> escalates to LLM!
    llm_called_agents.clear()
    assert (await _submit(sb, run_id, "PublishNotice", {
        "content": "请赵航立刻前往研讨室协助调试投影仪",
        "recipient_agent_ids": [zhao_id],
    })).status == ProcessStatus.APPLIED
    cursor = await _dispatch(sb, run_id, hub, cursor)
    await worker.process_once(limit=8)
    await _drain(sb, run_id)
    new_events = await sb.reads.events_after(run_id, cursor, limit=100)
    assert zhao_id in llm_called_agents
    assert any(
        e.type == EventType.DECISION_RECORDED
        and e.payload.get("agent_id") == zhao_id
        and e.payload.get("source") == "model"
        for e in new_events
    )
    cursor = new_events[-1].seq if new_events else cursor

    # 3. Exhaust budget -> next targeted notice triggers observable rule_fallback in /metrics!
    async with sb.sessions.begin() as session:
        run_row = await session.get(Run, run_id)
        run_row.max_model_requests = run_row.model_requests_used

    assert (await _submit(sb, run_id, "PublishNotice", {
        "content": "预算耗尽后测试定向降级",
        "recipient_agent_ids": [by_name["陈宇"]],
    })).status == ProcessStatus.APPLIED
    cursor = await _dispatch(sb, run_id, hub, cursor)
    await worker.process_once(limit=8)
    await _drain(sb, run_id)

    # 4. Verify DISTINCT ON DecisionReadService and /metrics aggregation
    rule_status, summaries = await sb.decisions_read.run_summaries(run_id)
    assert rule_status.mode == "hybrid"
    assert len(summaries) == 25
    assert (await sb.decisions_read.agent_status(run_id, zhao_id)).source == "model"

    metrics = await sb.queries.metrics(run_id)
    assert metrics.agent_count == 25
    assert metrics.core_agent_count == 8
    assert metrics.background_agent_count == 17
    assert metrics.budget.reserved == 0
    assert metrics.budget.used == metrics.budget.max
    assert metrics.model_calls.succeeded >= 1
    assert metrics.model_calls.total_input_tokens > 0
    assert metrics.decisions.model_decisions >= 1
    assert metrics.decisions.rule_decisions >= 17
    assert metrics.decisions.rule_fallbacks >= 1
