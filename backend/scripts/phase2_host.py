"""P8 small, isolated verification. No network provider unless explicitly authorized."""
import argparse
import asyncio
import json
from uuid import uuid4

from sqlalchemy import select

from app.application.command_processor import ProcessStatus
from app.application.decision_service import DecisionService
from app.application.replay_service import ReplayService
from app.application.rule_jobs import RuleJobWorker
from app.bootstrap import build_processor, build_resources
from app.cognition.host_speech import PROMPT_VERSION
from app.cognition.llm_strategy import LLMDecisionStrategy
from app.config import Settings
from app.domain.commands import CommandEnvelope, CommandKind
from app.domain.configuration import default_v3_config
from app.domain.decisions import ActionProposal
from app.infrastructure.postgres.budget import PostgresBudgetCoordinator
from app.infrastructure.postgres.experiments import build_experiment_service
from app.infrastructure.postgres.models import AgentState, Memory, ModelCall, Run
from app.infrastructure.postgres.observations import PostgresObservationStore
from app.infrastructure.postgres.replay import PostgresReplayStore
from app.infrastructure.postgres.repositories import PostgresCommandInbox
from app.infrastructure.postgres.rule_context import PostgresRuleContextReader
from app.infrastructure.postgres.rule_jobs import PostgresRuleJobStore
from app.infrastructure.postgres.runs import build_run_creation_service
from app.infrastructure.postgres.scheduler import PostgresSchedulerSource
from app.infrastructure.postgres.workbench import PostgresWorkbenchQueries
from app.ports.model_gateway import ModelResponse
from scripts.phase2_day import Campaign


class MockProvider:
    async def generate(self, request):
        if request.prompt.startswith("主持人 "):
            body = {"message": "本场续讲" + str(request.prompt.count("段 "))}
        else:
            body = {"action": "JOIN_ACTIVITY", "target": "tsinghua-lecture", "message": "开始"}
        return ModelResponse(text=json.dumps(body), input_tokens=0, output_tokens=0)


async def fixture(resources, gateway, index, scene, *, continue_scene=False):
    cfg = default_v3_config("tsinghua17_hybrid")
    act = cfg["activities"][index]
    aid = act["activity_id"]
    end = 91000 if not index else 86000
    act.update(starts_at_ms=1000, ends_at_ms=end)
    cfg["activities"] = [act]
    cfg["budget"]["max_model_requests"] = 4 if scene else 3
    places = {act["host_agent_id"]: act["location_id"]}
    if scene:
        places.update({"chen-yu": "auditorium-seats", "li-mu": "auditorium-hearth",
                       "gu-ze": "auditorium-seats"})
    cfg["agents"] = [dict(a, initial_location_id=places[a["agent_id"]], relationships={})
                     for a in cfg["agents"] if a["agent_id"] in places]
    host_profile = next(a for a in cfg["agents"] if a["agent_id"] == act["host_agent_id"])
    host_profile["goals"] = ["主持本场活动，到点立即在原地正式开讲，持续到活动结束，分四段讲解具体案例。"]
    tag = ("scene" if scene else "protocol") + str(index)
    rid = "host-" + tag + "-" + uuid4().hex[:10]
    sessions = resources.sessions
    if continue_scene:
        async with sessions() as session:
            saved, = (await session.scalars(select(Run))).all()
            failed, = (await session.scalars(select(ModelCall))).all()
            assert scene and saved.run_id.startswith("host-scene0-")
            assert (saved.status, saved.last_seq, saved.sim_time_ms) == ("RUNNING", 8, 1000)
            assert (saved.max_model_requests, saved.model_requests_used, saved.model_requests_reserved) == (4, 1, 0)
            assert failed.error_code == "invalid_model_output.message" and failed.prompt_version != PROMPT_VERSION
            rid = saved.run_id
    else:
        await build_experiment_service(sessions).create(rid, tag, cfg)
        await build_run_creation_service(sessions).create(rid, rid)
    inbox, processor = PostgresCommandInbox(sessions), build_processor(resources)
    reader = PostgresRuleContextReader(sessions, llm_enabled=True)
    jobs, queries = PostgresRuleJobStore(sessions), PostgresWorkbenchQueries(sessions)
    source = PostgresSchedulerSource(sessions)
    replay = ReplayService.from_source(PostgresReplayStore(sessions))
    store = PostgresObservationStore(sessions)
    service = DecisionService(LLMDecisionStrategy(gateway), budget=PostgresBudgetCoordinator(sessions),
                              llm_max_concurrency=1, max_retries=0, model_name=resources.settings.llm_model)

    async def send(kind, **payload):
        await inbox.append(CommandEnvelope(command_id=uuid4().hex, request_id=uuid4().hex,
                                           run_id=rid, type=kind, payload=payload))
        assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED

    if not continue_scene:
        await send(CommandKind.VALIDATE_CONFIG)
        await send(CommandKind.START)
    view = await queries.state(rid)
    host = view.activities[0].host_agent_id
    names = {a.agent_id: a.name for a in view.agents}
    print("RUN", rid, names[host], flush=True)

    async def act_as(actor, **fields):
        ctx = await reader.load(rid, actor)
        await send(CommandKind.PROPOSE_ACTION, run_epoch=ctx.run_epoch, agent_plan_version=ctx.agent_plan_version,
                   expires_at_sim_time_ms=ctx.sim_time_ms+60000, resource_revisions=[],
                   proposal=dict(agent_id=actor, source="model", summary="受控场景", **fields))

    class Controlled:
        async def decide(self, ctx, *, job_id):
            if ctx.agent_id == host:
                return await service.decide(ctx, job_id=job_id)
            # Fix audience membership without sending any listener requests.
            assert ctx.trigger_event_type == "ActionStarted"
            return ActionProposal(agent_id=ctx.agent_id, action="JOIN_ACTIVITY", source="model",
                                  target=aid, summary="受控听众",
                                  duration_ms=35000 if ctx.agent_name == "李沐" else None)

    worker = RuleJobWorker(jobs, reader, Controlled(), max_concurrency=1)

    async def drain(count):
        assert await worker.process_once() == count
        for _ in range(count):
            assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED

    async def complete():
        for action in await source.due_actions(rid):
            await source.enqueue_completion(action)
            assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED

    async def identity():
        async with sessions() as session:
            a = await session.get(AgentState, (rid, host))
            return a.action_id, a.activity_id, a.action_ends_at_ms, a.plan_version

    if scene and not continue_scene:
        await act_as(host, action="WAIT", target=None, activity_kind="work", duration_ms=120000)
    if not continue_scene:
        await processor.advance_time(rid, 1000)
    if scene and not continue_scene:
        await drain(1)
    else:
        if continue_scene:
            print("CONTROLLED_OPENING after invalid_model_output.message", flush=True)
        await act_as(host, action="JOIN_ACTIVITY", target=aid,
                     message="我们从二校门与校园中轴的关系谈起。" if not index else "请观察荷塘中亭子的倒影与岸线。")
    initial = await identity()
    assert initial[1:3] == (aid, end), initial[1:3]
    opening, = (await queries.events(rid, 0, 20, public_speech=True)).items
    assert opening.payload["activity_transition"] == "opening"
    await jobs.observe(opening)
    assert not await jobs.observe(opening)
    await store.record(opening, ())
    if scene:
        await drain(3)
    for slot in (2, 3, 4):
        if scene and slot == 3:
            await processor.advance_time(rid, 10000)
            await complete()
        now = (await queries.state(rid)).sim_time_ms
        await processor.advance_time(rid, 1000 + (slot-1)*25000 - now)
        assert await jobs.wake_due() == 1 and await jobs.wake_due() == 0
        await drain(1)
        assert initial == await identity()
        events = (await queries.events(rid, 0, 100)).items
        event = events[-1]
        outcome = event.payload.get("speech_outcome")
        print("SLOT", slot, outcome, event.seq, flush=True)
        assert event.payload.get("opportunity_index") == slot and outcome in ("spoken","truncated","silent")
        assert not event.payload.get("activity_transition")
        if speech := event.payload.get("public_speech"):
            expected = {i for i, name in names.items() if slot == 2 or name != "李沐"}
            assert set(speech["recipient_agent_ids"]) == expected
            await store.record(event, ())
            assert not await store.record(event, ())
            async with sessions() as session:
                rows = (await session.scalars(select(Memory).where(Memory.source_event_id == event.event_id))).all()
                assert sorted(m.agent_id for m in rows) == sorted(expected)
                assert all(m.topics == ["public_speech", aid, host] and speech["message"] in m.content for m in rows)
            live = await queries.state(rid)
            assert live.activities == (await replay.view_at(rid, seq=event.seq)).state.activities
            assert (await replay.view_at(rid, seq=event.seq-1)).state.activities[0].speech_count == speech["speech_index"]-1
        await jobs.observe(event)
        assert await worker.process_once() == 0
    await processor.advance_time(rid, end-76000)
    await complete()
    final = await queries.state(rid)
    assert final.activities[0].status == "ended" and not final.activities[0].listener_agent_ids
    assert final.activities[0].speech_count >= 3
    events = (await queries.events(rid, 0, 100)).items
    assert sum(e.payload.get("activity_transition") == "opening" for e in events) == 1
    done, = (e for e in events if e.type == "ActionCompleted" and e.payload.get("action_id") == initial[0])
    await jobs.observe(done)
    # Check the ordinary post-completion path without spending a further paid request.
    assert await RuleJobWorker(jobs, reader, DecisionService()).process_once() == 1
    assert (await processor.process_next(rid)).status == ProcessStatus.APPLIED
    await send(CommandKind.STOP)
    async with sessions() as session:
        calls = (await session.scalars(select(ModelCall).where(ModelCall.run_id == rid))).all()
        assert len(calls) == (4 if scene else 3)
        assert sum(c.prompt_version == PROMPT_VERSION for c in calls) == 3
        assert all(c.request_status == "succeeded" for c in calls)
        assert [c.error_code for c in calls if c.error_code] == (
            ["invalid_model_output.message"] if continue_scene else [])
        print("AUDIT", len(calls), sum(c.input_tokens or 0 for c in calls), sum(c.output_tokens or 0 for c in calls))
        assert (await session.get(Run, rid)).model_requests_reserved == 0


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("mock", "protocol", "scene"))
    parser.add_argument("--continue-scene", action="store_true")
    parser.add_argument("--verify-opening", action="store_true", help="fresh autonomous scene in a separate database")
    args = parser.parse_args()
    stage = args.stage
    if args.continue_scene and stage != "scene":
        parser.error("only the saved scene can be continued")
    if args.verify_opening and (args.continue_scene or stage != "scene"):
        parser.error("opening verification requires a fresh scene")
    live = stage != "mock"
    settings = Settings(_env_file=None, llm_enabled=live, embedding_enabled=False, llm_max_retries=0,
                        llm_base_url="https://api.deepseek.com", llm_model="deepseek-flash")
    expected_database = "campus_test_host_" + ("opening" if args.verify_opening else stage)
    if settings.sqlalchemy_url.database != expected_database or (live and not settings.llm_api_key.get_secret_value()):
        raise SystemExit("dedicated test database and authorized key required")
    resources = build_resources(settings)
    campaign = Campaign("knowledge")
    gateway = campaign.gateway(settings) if live else MockProvider()
    try:
        async with resources.sessions() as session:
            if not args.continue_scene and await session.scalar(select(Run.run_id).limit(1)):
                raise RuntimeError("requires fresh test database")
        if live:
            gateway.max_http_requests = 6 if stage == "protocol" else (3 if args.continue_scene else 4)
        if stage != "scene":
            for index in (0, 1):
                await fixture(resources, gateway, index, False)
        if stage != "protocol":
            await fixture(resources, gateway, 0, True, continue_scene=args.continue_scene)
        print("VERIFIED", stage, flush=True)
    finally:
        if live:
            print("HTTP", gateway.http_requests, flush=True)
            await gateway.aclose()
        await resources.close()


if __name__ == "__main__":
    asyncio.run(main())
