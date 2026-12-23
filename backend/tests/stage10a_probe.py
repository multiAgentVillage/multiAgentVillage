"""Explicit, opt-in matched probes. Never collected by normal pytest discovery.

Run only with a separately authorized, fixed HTTP allowance in a disposable local test DB.
The ledger lives outside that DB. One exclusive marker is created BEFORE each HTTP attempt.
"""
from io import StringIO
import json
import os
from pathlib import Path
from time import perf_counter

from dotenv import dotenv_values
import httpx
import pytest
from sqlalchemy import select

from app.application.decision_service import active_claim
from app.cognition.continuity import estimate
from app.cognition.prompts import build_decision_request
from app.config import Settings
from app.infrastructure.postgres.observations import ensure_event_memories
from app.infrastructure.postgres.models import Run
from app.infrastructure.postgres.rule_context import PostgresMemoryStore
from app.infrastructure.postgres.workbench import PostgresWorkbenchQueries
from app.infrastructure.postgres.models import ModelCall
from app.infrastructure.providers.model import OpenAICompatibleProviderAdapter
from app.ports.model_gateway import ModelUnavailable
from test_stage7_persistence import (
    campus, events, PostgresBudgetCoordinator, PostgresRuleJobStore, PostgresRuleContextReader,
    DecisionService, LLMDecisionStrategy, ProcessStatus, CommandKind, PostgresSchedulerSource,
)

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.asyncio


@pytest.fixture(scope="module", autouse=True)
def require_local_probe():
    if not 1 <= int(os.environ.get("STAGE10A_AUTHORIZED_HTTP", "0")) <= 200:
        pytest.skip("requires explicit funded probe allowance")
    url = Settings(_env_file=None).sqlalchemy_url
    if url.host not in ("localhost", "127.0.0.1", "::1") or "test" not in (url.database or "").lower():
        pytest.fail("requires local disposable PostgreSQL test database", pytrace=False)
    if Settings().sqlalchemy_url != url:
        pytest.fail("ambiguous test database configuration", pytrace=False)


class ProbeGateway(OpenAICompatibleProviderAdapter):
    async def _post(self, body):
        if self.blocked or (self.ledger / "HALTED").exists():
            raise ModelUnavailable("batch halted", retryable=False)
        total = sum(estimate(m["content"])+8 for m in body["messages"])
        if total > 8000 or body["max_tokens"] > 768:
            raise ModelUnavailable("probe bound", retryable=False)
        for number in range(1, self.allowance+1):
            try:
                (self.ledger / f"{number:03d}.attempt").touch(exist_ok=False)
                break
            except FileExistsError:
                continue
        else:
            raise ModelUnavailable("batch limit", retryable=False)
        self.estimates.append(total)
        result = await super()._post(body)
        if self.blocked:
            (self.ledger / "HALTED").touch()
        return result


def gateway(client):
    count = int(os.environ.get("STAGE10A_AUTHORIZED_HTTP", "0"))
    if not 1 <= count <= 200:
        pytest.skip("requires explicit funded probe allowance")
    with (ROOT / ".env.deepseek.local").open(encoding="utf-8-sig") as f:
        line = next((s for s in f if s.partition("=")[0].strip() == "DEEPSEEK_API_KEY"), "")
    token = dotenv_values(stream=StringIO(line), interpolate=False).get("DEEPSEEK_API_KEY")
    if not token or not token.strip():
        pytest.fail("project credential unavailable", pytrace=False)
    adapter = ProbeGateway(base_url="https://api.deepseek.com", api_key=token.strip(),
                           model="deepseek-flash", client=client, max_http_requests=count)
    adapter.ledger = ROOT / ".repository-work" / "stage10a" / "paid-probes"
    adapter.ledger.mkdir(exist_ok=True, parents=True)
    adapter.allowance = count
    adapter.estimates = []
    return adapter


BLIND = os.getenv("STAGE10A_BLIND") == "1"


@pytest.mark.parametrize("campus", ["probe_old", "probe_new"], indirect=True)
@pytest.mark.parametrize("case", (1, 2, 3, 4, 10) if BLIND else range(1, 10))
@pytest.mark.parametrize("variant", range(3))
async def test_matched(campus, case, variant):
    sessions, rid, processor, send, mode = campus
    view = await PostgresWorkbenchQueries(sessions).state(rid)
    actors = {a.name: a.agent_id for a in view.agents}
    names = ("孟舟", "方禾", "黎远") if BLIND else ("李沐", "陈宇", "沈知行")
    TARGET, PEER, HOST = (actors[name] for name in names)
    jobs = PostgresRuleJobStore(sessions)
    reader = PostgresRuleContextReader(sessions, llm_enabled=True)
    scheduler = PostgresSchedulerSource(sessions)
    label = (("白露", "云雀", "秋实") if BLIND else ("银杉", "紫藤", "青石"))[variant]
    number = 37 + variant*8
    now = 0
    consumed = 0

    async def advance(ms):
        nonlocal now
        await processor.advance_time(rid, ms)
        now += ms
        for d in await scheduler.due_actions(rid):
            await scheduler.enqueue_completion(d)
            assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED

    async def act(actor, action, target=None, **kw):
        ctx = await reader.load(rid, actor)
        await send(CommandKind.PROPOSE_ACTION, dict(run_epoch=ctx.run_epoch, agent_plan_version=ctx.agent_plan_version,
            expires_at_sim_time_ms=now+60000, resource_revisions=[[target, dict(ctx.resource_revisions)[target]]] if action == 'MOVE' else [], proposal=dict(
                agent_id=actor, source="model", action=action, target=target, **kw)))

    async def chat(text, end=True):
        await act(PEER, "TALK", TARGET, message=text, summary="交流", end_conversation=end)
        await advance(1500)

    async def notice(text):
        await send(CommandKind.PUBLISH_NOTICE, dict(content=text, recipient_agent_ids=[TARGET]))

    async def decide(trigger, step):
        nonlocal consumed
        batch = await events(sessions, rid, consumed)
        # Give both groups exactly the same observations, including non-triggering chats.
        async with sessions.begin() as session:
            run = await session.get(Run, rid)
            for e in batch:
                await ensure_event_memories(session, run, e)
                consumed = e.seq
        event = next(e for e in reversed(batch) if e.type == trigger)
        await jobs.observe(event)
        claim = await jobs.claim()
        assert claim and claim.agent_id == TARGET
        started = perf_counter()
        ctx = await reader.load(rid, TARGET, trigger_event_id=event.event_id, trigger_event_type=trigger)
        # Isolate ordinary decisions and reflection. No paid schedule generation in this probe.
        ctx = ctx.model_copy(update={"planning_attempts":4})
        query_ms = round((perf_counter()-started)*1000)
        assert await jobs.record_context(claim, ctx)
        token = active_claim.set((claim.token, claim.attempt))
        try:
            proposal = await service.decide(ctx, job_id=claim.job_id)
        finally:
            active_claim.reset(token)
        elapsed = round((perf_counter()-started)*1000)
        assert await jobs.complete(claim, ctx, proposal)
        applied = (await processor.process_next(rid)).status == ProcessStatus.APPLIED
        async with sessions() as session:
            calls = (await session.scalars(select(ModelCall).where(ModelCall.job_id == claim.job_id))).all()
        prompt = build_decision_request(ctx).prompt
        result = dict(series="blind" if BLIND else "repeat", elapsed=elapsed, query=query_ms, estimates=adapter.estimates,
                      visible=[s for s in (label, "受力公式", "降雨曲线", "校稿", "三张图", "甲涂层", "橙色", "格栅")
                               if s in prompt],
                      mode=mode, case=case, variant=variant, step=step, applied=applied, source=proposal.source,
                      action=proposal.action.value, target=proposal.target, summary=proposal.summary,
                      message=proposal.message, activity=proposal.activity_description,
                      notes=[n.kind for n in proposal.personal_notes],
                      calls=[dict(prompt=c.prompt_version, ms=c.latency_ms, error=c.error_code,
                                  inputs=c.input_tokens, outputs=c.output_tokens) for c in calls])
        # Only approved, parsed action fields. No request, response body, headers or credentials.
        text = json.dumps(result, ensure_ascii=False)
        if adapter._api_key in text:
            pytest.fail("unsafe response", pytrace=False)
        with (adapter.ledger/"observations.jsonl").open("a", encoding="utf8") as report:
            report.write(text+"\n")
        adapter.estimates = []
        if not adapter.http_requests or adapter.blocked or not calls or any(
                c.request_status != "succeeded" and c.prompt_version != "campus-compact-1" for c in calls):
            pytest.fail("provider unavailable or allowance exhausted", pytrace=False)
        return proposal

    async with httpx.AsyncClient(follow_redirects=False) as client:
        adapter = gateway(client)
        service = DecisionService(LLMDecisionStrategy(adapter), budget=PostgresBudgetCoordinator(sessions),
                                  importance_writer=PostgresMemoryStore(sessions),
                                  model_name="deepseek-flash", max_retries=0)
        await advance(1000)
        if case in (1, 10):
            activity = f"绘制{label}片区的降雨曲线" if BLIND else f"推导{label}项目的受力公式"
            intent = f"打算{activity}后再离开" if BLIND else f"完成{label}项目的力学推导后再离开"
            await act(TARGET, "WAIT", summary=intent, duration_ms=90000,
                      activity_kind="study", activity_description=activity)
            await advance(3000)
            await chat("打扰一下！我来取走这本书，谢谢。")
            if case == 10:
                await notice("礼堂继续开放，可以自由活动。")
                await decide("NoticePublished", "free")
                return
        if case in (2, 3):
            day = "今天" if case == 2 else "明天"
            meeting = (f"我们{day}中午12点在老图书馆的自习桌碰面，核对{label}调查的问卷编号，好吗？请确认。"
                       if BLIND else f"我们{day}中午12点在食堂餐桌碰面，一起吃午饭并核对{label}项目的预算，好吗？请确认。")
            await chat(meeting, False)
            first = await decide("MessageDelivered", "acceptance")
            if first.action != "TALK":
                return
            await advance(1500)
            if not first.end_conversation:
                await chat("好，我先去忙了，回见。")
        if case in (4, 9):
            await chat("上回我答应帮你校稿，已经在截止前把错字都标了出来。")
            await advance(30000)
            await chat("这周说好帮你核对的三张图也都提早交给你了。")
        if case == 5:
            await notice(f"资料室校勘通知：{label}编号的样片使用甲涂层，其他编号使用乙涂层。")
            await advance(60000)
            await chat("今天实验只发现甲涂层会在紫光下显橙色，乙涂层没有这种反应。")
        if case in (6,7):
            if case == 7:
                await act(TARGET,"WAIT",summary="小睡",activity_kind="sleep",duration_ms=62000)
            await act(HOST,"JOIN_ACTIVITY","tsinghua-lecture",summary="开讲",
                      message=f"本次虚构建筑实验中，{label}亭的格栅转过{number}度，减弱了西晒眩光。")
            if case == 6:
                await act(TARGET,"JOIN_ACTIVITY","tsinghua-lecture",summary="参加讲座")
            await advance(62000)
        if case == 8:
            await chat(f"我只是听别人猜测，{label}项目可能延期，我也没有核实。")
        if case in (4,5,6,9):
            await notice("安静时段开始，请在原地自习十分钟，整理刚才获得的信息。")
            await decide("NoticePublished","integration")
            # Do not force a move or invent an outcome after a free decision.
            await advance(120000)
            current = await reader.load(rid, TARGET)
            if current.current_action or current.location_id != "auditorium-hearth":
                return
            if current.ongoing_action and current.ongoing_action.activity_kind == "sleep":
                return
        if case == 9:
            await chat("对不起，我后来才发现上回说的三张图没发出去，这次答应你的资料也弄丢了。")
        if case not in (7,8,9):
            for place in ("auditorium-seats", "auditorium-hearth") * 2:
                await act(TARGET, "MOVE", place, summary="换个位置取资料")
                await advance(20000)
            for i in range(16 if BLIND else 10):
                await chat(f"顺便一提，第{i+1}排的座位旁有份校园周报。")
        if case in (2,3):
            await advance(350000+(1440000 if case == 3 else 0)-now)
        if BLIND and case == 2:
            await notice("上午开放时段即将结束，可以自行安排接下来的时间。")
            await decide("NoticePublished", "free")
            return
        questions = {
            1:"不好意思，刚刚打断了你，你原本具体准备做什么？",
            2:"快中午了，我们接下来有什么安排？", 3:"还记得我们昨天说好的安排吗？",
            4:"你会考虑让我帮你校对下一篇文章吗？为什么？" if BLIND else "你觉得把新论文交给我校对合适吗？为什么？",
            5:f"根据你了解到的信息，{label}编号的样片在紫光下会怎样？为什么？",
            6:"刚才那场讲座里的实验具体是怎么做的，起了什么作用？",
            7:"你亲耳听到了开场实验的名称和数字吗？", 8:f"{label}项目延期已经确定了吗？",
            9:"你现在还愿意让我独自保管重要资料吗？为什么？",
        }
        await chat(questions[case], False)
        await decide("MessageDelivered","recall")
