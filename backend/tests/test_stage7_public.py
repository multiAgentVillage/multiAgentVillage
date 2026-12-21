"""Stage 7 Phase 2 deterministic command, event and audience boundaries."""
import json

import pytest

from app.cognition.perception import PerceptionService
from app.cognition.prompts import parse_llm_decision
from app.domain.activities import activity_view
from app.domain.configuration import ConfigurationError, default_v3_config, validate_config
from app.domain.decisions import KnownActivityView
from app.domain.errors import CommandRejected
from app.domain.maps import load_map_manifest
from app.ports.model_gateway import InvalidModelOutput
from test_stage7_time_routine import World, context, waiting

HOST = "shen-zhixing"
LECTURE = "tsinghua-lecture"


def place(sim, name, loc="auditorium-seats"):
    actor = sim.world.agents[name]
    manifest = load_map_manifest(sim.cfg["map_id"])
    tile = manifest.spot(loc).effective_slots()[0]
    actor.position = manifest.enrich_position(**manifest.tile_center(tile.x, tile.y))
    actor.location_id = loc
    return actor


def join(sim, name, message=None, **options):
    return sim.propose(waiting(agent_id=name, action="JOIN_ACTIVITY", target=LECTURE,
                               duration_ms=None, message=message, **options))


def view(sim):
    w = sim.world
    return activity_view(sim.cfg, w.activities[LECTURE], w.agents.values(), w.sim_time_ms)


def test_config_legacy_and_invalid():
    for patch in (dict(host_agent_id=None), dict(host_agent_id="absent"), dict(activity_type="open"),
                  dict(participant_location_ids=["lotus-pavilion"]), dict(ends_at_ms=180000),
                  dict(participant_location_ids=[]), dict(description="a"*301)):
        cfg = default_v3_config("tsinghua17")
        cfg["activities"][0].update(patch)
        with pytest.raises(ConfigurationError):
            validate_config(cfg)
    cfg = default_v3_config("tsinghua17")
    for a in cfg["activities"]:
        for key in ("activity_type", "description", "participant_location_ids", "host_agent_id"):
            a.pop(key, None)
    assert validate_config(cfg)["activities"] == cfg["activities"]


def test_audience_and_continuous_host():
    sim = World()
    host = place(sim, HOST, "auditorium-stage")
    for name in ("chen-yu", "li-mu", "gu-ze", "wang-yue"):
        place(sim, name)
    sim.advance(179999)
    with pytest.raises(CommandRejected):
        join(sim, HOST, "提前")
    sim.advance(1)
    assert view(sim)["status"] == "waiting_host"
    with pytest.raises(CommandRejected):
        join(sim, "chen-yu")
    sim.propose(waiting(agent_id="wang-yue", activity_kind="sleep", duration_ms=120000))
    events = join(sim, HOST, "青梧47")
    assert "青梧47" not in events[0].model_dump_json()
    assert set(PerceptionService().visible_agents(events[-1])) == {HOST, "chen-yu", "li-mu", "gu-ze"}
    identity = host.action_id, host.plan_version, host.action_ends_at_ms
    assert host.plan["next_evaluation_at_sim_time_ms"] == 205000
    join(sim, "chen-yu")
    join(sim, "li-mu")
    sim.propose(waiting())
    assert view(sim)["listener_agent_ids"] == ["chen-yu"]
    with pytest.raises(CommandRejected):
        join(sim, HOST, "再次开场")
    with pytest.raises(CommandRejected):
        join(sim, HOST, "抢讲", continue_current=host.action_id)
    for i, text in enumerate(("松影26", "北窗计划", None), 2):
        sim.advance(25000)
        event, = join(sim, HOST, text, continue_current=host.action_id)
        assert event.payload["opportunity_index"] == i
        assert (host.action_id, host.plan_version, host.action_ends_at_ms) == identity
        if i == 2:
            assert set(PerceptionService().visible_agents(event)) == {HOST, "chen-yu"}
            place(sim, "lin-xia", "auditorium-hearth")
            join(sim, "lin-xia")
        if i == 3:
            assert set(PerceptionService().visible_agents(event)) == {HOST, "chen-yu", "lin-xia"}
        if i == 4:
            assert not event.payload.get("public_speech")
        assert sim.fold.activities[LECTURE].state == sim.world.activities[LECTURE].state
    assert view(sim)["speech_count"] == 3
    sim.advance(15000)
    assert view(sim)["status"] == "ended"
    assert len(sim.finish(host)) == 1
    with pytest.raises(CommandRejected):
        join(sim, "li-mu")


def test_interrupted_recovery_and_open():
    sim = World()
    host = place(sim, HOST, "auditorium-stage")
    place(sim, "li-mu", "auditorium-stage")
    sim.advance(181000)
    join(sim, HOST, "开场")
    with pytest.raises(CommandRejected):
        join(sim, "li-mu")
    student = place(sim, "li-mu")
    join(sim, "li-mu")
    sim.advance(5000)
    events = sim.propose(waiting(agent_id=HOST))
    assert events[-1].payload["reason"] == "host_left"
    assert not student.action_id and view(sim)["status"] == "interrupted"
    assert sim.fold.activities[LECTURE].state == sim.world.activities[LECTURE].state
    resumed = join(sim, HOST, "回来了")[-1]
    assert resumed.payload["activity_transition"] == "recovery"
    assert host.plan["next_evaluation_at_sim_time_ms"] == 231000
    assert view(sim)["listener_agent_ids"] == []
    assert view(sim)["first_started_at_ms"] == 181000
    sim.advance(330000)
    place(sim, "gu-ze", "canteen-coffee-bar")
    sim.propose(waiting(agent_id="gu-ze", action="JOIN_ACTIVITY", target="zijing-coffee-chat"))
    assert sim.world.agents["gu-ze"].activity_id == "zijing-coffee-chat"


def test_parser_requires_host_words():
    act = KnownActivityView(activity_id="a", name="讲座", location_id="x", location_name="讲台",
                            starts_at_ms=0, ends_at_ms=60000, activity_type="hosted",
                            host_agent_id=HOST, status="waiting_host")
    ctx = context(agent_id=HOST, location_id="x", known_activities=(act,))
    for msg in (None, "a"*161, "青梧47"):
        data = json.dumps(dict(action="JOIN_ACTIVITY", target="a", message=msg))
        if msg == "青梧47":
            assert parse_llm_decision(data, ctx).proposal.message == msg
        else:
            with pytest.raises(InvalidModelOutput):
                parse_llm_decision(data, ctx)


def intent(sim, actor, aid=LECTURE, **fields):
    from app.domain.activities import places

    w = sim.world
    cfg = next(a for a in sim.cfg["activities"] if a["activity_id"] == aid)
    activity = w.activities[aid]
    info = activity_view(sim.cfg, activity, w.agents.values(), w.sim_time_ms)
    legal = places(cfg, actor.agent_id)
    known = KnownActivityView(
        activity_id=aid, name=cfg["name"], location_id=legal[0], location_name="现场",
        starts_at_ms=activity.starts_at_ms, ends_at_ms=activity.ends_at_ms,
        activity_type=cfg["activity_type"], host_agent_id=cfg.get("host_agent_id"),
        places=tuple(legal), status=info["status"], transition_version=activity.state.get("transition_version", 0),
    )
    ctx = context(agent_id=actor.agent_id, location_id=actor.location_id, known_activities=(known,),
                  sim_time_ms=w.sim_time_ms, campus_clock=sim.clock,
                  arena_id=known.arena_id)
    return parse_llm_decision(json.dumps(dict(action="JOIN_ACTIVITY", target=aid, **fields)), ctx).proposal


@pytest.mark.parametrize("name,spot,aid", [
    (HOST, "auditorium-stage", LECTURE), ("chen-yu", "auditorium-seats", LECTURE),
    ("li-mu", "canteen-coffee-bar", "zijing-coffee-chat"),
])
def test_early_join_only_waits_until_start(name, spot, aid):
    sim = World()
    actor = place(sim, name, spot)
    activity = sim.world.activities[aid]
    sim.advance(activity.starts_at_ms-2000)
    p = intent(sim, actor, aid, message="提前正文" if name == HOST else None,
               activity_description="提前正文", location_note="提前正文", summary="提前正文", duration_minutes=90)
    assert p.action == "WAIT" and p.source == "model" and not p.target
    assert "提前正文" not in p.model_dump_json()
    sim.advance(1000)
    events = sim.propose(p)
    assert actor.action_type == "WAIT" and actor.action_ends_at_ms == activity.starts_at_ms
    assert not actor.activity_id and not activity.participants
    assert not any(e.payload.get("public_speech") or e.payload.get("activity_transition") for e in events)
    assert "deferred_join" not in actor.action_payload and actor.action_payload["activity_kind"] == "other"
    sim.advance(1000)
    sim.finish(actor)
    assert not actor.action_id and not activity.participants
    with pytest.raises(CommandRejected):
        sim.propose(p)
    if name == HOST:
        with pytest.raises(InvalidModelOutput):
            intent(sim, actor)
        assert sim.propose(intent(sim, actor, message="真正开场"))[-1].payload["public_speech"]["message"] == "真正开场"
    elif aid != LECTURE:
        sim.propose(intent(sim, actor, aid))
        assert actor.activity_id == aid


@pytest.mark.parametrize("factor", [60, 120])
def test_wait_for_host_and_recovery_is_interruptible_and_bounded(factor):
    sim = World(factor)
    place(sim, HOST, "auditorium-stage")
    student = place(sim, "li-mu", "auditorium-hearth")
    other = place(sim, "chen-yu")
    sim.advance(180000)
    late = intent(sim, other)
    sim.propose(intent(sim, student))
    assert student.action_ends_at_ms == 180000 + sim.clock.duration(10)
    sim.advance(1000)
    event = join(sim, HOST, "开始")[-1]
    assert student.agent_id in event.payload["perceived_agent_ids"] and not view(sim)["listener_agent_ids"]
    with pytest.raises(CommandRejected):
        sim.propose(late)
    sim.propose(intent(sim, student))
    sim.propose(waiting(agent_id=HOST))
    sim.propose(intent(sim, student))
    assert student.action_type == "WAIT" and student.action_ends_at_ms == 181000 + sim.clock.duration(10)
    recovery = join(sim, HOST)[-1]
    assert student.agent_id in recovery.payload["perceived_agent_ids"] and not student.activity_id
    sim.propose(waiting(agent_id=HOST))
    sim.advance(88000)
    sim.propose(intent(sim, other))
    assert other.action_ends_at_ms == 270000
    sim.advance(1000)
    with pytest.raises(InvalidModelOutput):
        intent(sim, other)


def test_deferred_join_rechecks_eligibility():
    sim = World()
    student = place(sim, "li-mu", "auditorium-stage")
    with pytest.raises(InvalidModelOutput):
        intent(sim, student)
    student = place(sim, "li-mu")
    with pytest.raises(InvalidModelOutput):
        intent(sim, student, message="旁听者广播")
    p = intent(sim, student)
    student.position = {}
    with pytest.raises(CommandRejected):
        sim.propose(p)
    place(sim, "li-mu")
    sim.world.locations[student.location_id].is_open = False
    with pytest.raises(CommandRejected):
        sim.propose(p)
    sim.world.locations[student.location_id].is_open = True
    sim.world.activities[LECTURE].status = "cancelled"
    with pytest.raises(InvalidModelOutput):
        intent(sim, student)
    with pytest.raises(CommandRejected):
        sim.propose(p)


@pytest.mark.asyncio
async def test_recipient_failure_releases_pair_without_fake_reply():
    from app.domain.strategies import RuleDecisionStrategy
    from app.domain.decisions import ActiveConversationView
    sim = World()
    sender = sim.world.agents["li-mu"]
    receiver = sim.world.agents["wang-yue"]
    sim.propose(waiting(action="TALK", target=receiver.agent_id, message="私聊", duration_ms=None))
    sim.advance(1500)
    sim.finish(sender)
    conv = receiver.state["active_conversation"]
    reply = await RuleDecisionStrategy().decide(context(
        agent_id=receiver.agent_id, active_conversation=ActiveConversationView(
            conversation_id=conv["conversation_id"], partner_agent_id=sender.agent_id,
            partner_name="李沐", turn=1, max_turns=4)))
    with pytest.raises(CommandRejected):
        sim.propose(reply.model_copy(update={"release_turn": 2}))
    decision, released = sim.propose(reply)
    assert released.payload["reason"] == "conversation_failed"
    assert len(sim.memories) == 1
    for actor in (sender, receiver):
        assert not actor.state["active_conversation"]
        assert not sim.fold.agents[actor.agent_id].state.get("active_conversation")
        assert actor.state["encounter_cooldowns"]


def test_moving_recipient_uses_physical_tile_and_missing_host():
    sim = World()
    place(sim, HOST, "auditorium-stage")
    late = place(sim, "gu-ze")
    sim.advance(180000)
    sim.propose(waiting(agent_id="gu-ze", action="MOVE", target="lotus-pavilion", duration_ms=None))
    sim.advance(late.action_ends_at_ms - sim.world.sim_time_ms - 1)
    event = join(sim, HOST, "开始")[-1]
    assert "gu-ze" not in event.payload["perceived_agent_ids"]
    assert late.action_type == "MOVE"
    absent = World()
    absent.advance(270000)
    assert view(absent)["status"] == "not_held"


def test_host_short_completion_and_skipped_slot():
    sim = World()
    host = place(sim, HOST, "auditorium-stage")
    place(sim, "li-mu")
    sim.advance(180000)
    join(sim, HOST, "开始", until_sim_time_ms=240000)
    join(sim, "li-mu")
    sim.advance(50000)
    with pytest.raises(CommandRejected):
        join(sim, HOST, "过期", continue_current=host.action_id, opportunity_index=2)
    event, = join(sim, HOST, "第三次", continue_current=host.action_id, opportunity_index=3)
    assert event.payload["public_speech"]["speech_index"] == 2
    sim.advance(10000)
    completed, interrupted = sim.finish(host)
    assert interrupted.payload["reason"] == "host_left"
    assert completed.payload["activity_transition"] == "interrupted"
    assert view(sim)["listener_agent_ids"] == []


@pytest.mark.asyncio
async def test_format_retry_counts_each_http_attempt():
    import httpx
    from app.application.decision_service import DecisionService
    from app.cognition.llm_strategy import LLMDecisionStrategy
    from app.infrastructure.providers.model import OpenAICompatibleProviderAdapter

    calls = []
    class Budget:
        async def reserve(self, *args, **kwargs):
            if len(calls) >= 2:
                return None
            calls.append("running")
            return str(len(calls))

        async def settle(self, call_id, *args, **kwargs):
            calls[int(call_id)-1] = kwargs["request_status"]

    def handler(req):
        if "response_format" in json.loads(req.content):
            return httpx.Response(400, text="response_format unsupported")
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"action":"WAIT"}'}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = OpenAICompatibleProviderAdapter(base_url="https://example.invalid", api_key="",
                                                   model="fake", client=client)
        service = DecisionService(LLMDecisionStrategy(adapter), budget=Budget())
        ctx = context(planning_attempts=4)
        assert (await service.decide(ctx, job_id="a")).source == "model"
        assert (await service.decide(ctx, job_id="b")).source == "rule"
        assert calls == ["failed", "succeeded"] and adapter.http_requests == 2


def test_campaign_restart_and_independent_slots(tmp_path, monkeypatch):
    from pathlib import Path
    from runpy import run_path
    from app.ports.model_gateway import ModelUnavailable
    backend = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(backend))
    campaign = run_path(str(backend / "scripts" / "phase2_day.py"))["Campaign"]
    assert campaign("control").config()["activities"][-1]["starts_at_ms"] == 600000
    assert campaign("competition-1").config() == campaign("competition-2").config()
    assert len(campaign("knowledge").config()["agents"]) == 7
    first = campaign("control", tmp_path)
    first.claim()
    restart = campaign("control", tmp_path)
    restart.limit = 2
    restart.claim()
    assert restart.index == 2
    with pytest.raises(ModelUnavailable):
        restart.claim()
    restart.halt()
    with pytest.raises(ModelUnavailable):
        campaign("competition-2", tmp_path).claim()
    campaign("knowledge", tmp_path).claim()
    with pytest.raises(ValueError):
        campaign("other", tmp_path)


def test_host_turns_down_private_chat_and_can_leave_to_start_one():
    sim = World()
    host = place(sim, HOST, "auditorium-stage")
    listener = place(sim, "chen-yu")
    other = place(sim, "gu-ze", "auditorium-stage")
    sim.advance(180000)
    join(sim, HOST, "大家好")
    join(sim, listener.agent_id)
    with pytest.raises(CommandRejected):
        sim.propose(waiting(agent_id=other.agent_id, action="TALK", duration_ms=None,
                            target=HOST, message="能聊聊吗"))
    sim.propose(waiting(agent_id=HOST, action="TALK", duration_ms=None, target=other.agent_id, message="讨论一下"))
    assert host.action_type == "TALK"
    assert not listener.action_id and view(sim)["status"] == "interrupted"
    assert sim.fold.agents[listener.agent_id].plan_version == listener.plan_version


def test_same_start_reminders_merge_and_sleep_does_not_receive_recovery():
    sim = World()
    host = place(sim, HOST, "auditorium-stage")
    sim.cfg["activities"][2].update(host_agent_id=HOST, starts_at_ms=180000, ends_at_ms=275000)
    sim.propose(waiting(agent_id=HOST, duration_ms=300000))
    assert host.plan["wake_reasons"] == ["host:tsinghua-lecture", "host:xuetang-ai-seminar"]
    sim.advance(180000)
    join(sim, HOST, "开始")
    assert len(host.plan["host_reminders"]) == 2
    place(sim, "wang-yue")
    sim.propose(waiting(agent_id="wang-yue", activity_kind="sleep", duration_ms=90000))
    sim.propose(waiting(agent_id=HOST))
    sim.advance(1000)
    recovery = join(sim, HOST)[-1]
    assert recovery.payload["activity_transition"] == "recovery"
    assert "public_speech" not in recovery.payload and "wang-yue" not in recovery.payload["perceived_agent_ids"]
    assert host.plan["next_evaluation_at_sim_time_ms"] == 205000


def test_invalid_slot_and_late_host_do_not_create_extra_opportunities():
    sim = World()
    host = place(sim, HOST, "auditorium-stage")
    host.location_id = "auditorium-seats"
    sim.advance(261000)
    with pytest.raises(CommandRejected):
        join(sim, HOST, "开讲")
    host.location_id = "auditorium-stage"
    join(sim, HOST, "只剩九分钟")
    assert host.action_ends_at_ms == 270000
    assert host.plan["next_evaluation_at_sim_time_ms"] is None
    sim.advance(9000)
    with pytest.raises(CommandRejected):
        join(sim, HOST, "过期", continue_current=host.action_id)
    assert view(sim)["status"] == "ended"
