"""Phase 1 feedback: service information must never schedule or gate actions."""
from copy import deepcopy
import json

import pytest

from app.cognition.memory import CandidateMemory, MemoryRetriever
from app.cognition.prompts import build_decision_request, build_plan_request, parse_llm_decision
from app.domain.campus_clock import TSINGHUA_MEALS_V1, meal_hours_for
from app.domain.configuration import ConfigurationError, default_v3_config, validate_config
from app.domain.decisions import KnownActivityView, KnownLocation, MemoryRefView, RuleScheduleItem
from app.domain.maps import load_map_manifest
from app.infrastructure.postgres.rule_context import _build_trigger_summary
from test_stage7_time_routine import context


def campus(**changes):
    manifest = load_map_manifest("tsinghua-grid-v1")
    origin = manifest.spot("dorm-302-beds")
    places = tuple(KnownLocation(location_id=s.location_id, name=s.name,
                                 position={"x": s.position.x, "y": s.position.y})
                   for s in manifest.spots)
    data = dict(location_id=origin.location_id, initial_location_id=origin.location_id,
                location_name=origin.name, map_id=manifest.map_id, known_locations=places,
                tile=(origin.tile.x, origin.tile.y), meal_hours=TSINGHUA_MEALS_V1)
    return context(**{**data, **changes})


def lecture(host=False, status="active", spot=None, **changes):
    places = ("auditorium-stage",) if host else ("auditorium-seats", "auditorium-hearth")
    spot = spot or places[0]
    location = load_map_manifest("tsinghua-grid-v1").spot(spot)
    slot = location.effective_slots()[-1]
    act = KnownActivityView(activity_id="a", name="讲座", location_id=places[0], location_name="礼堂",
                            places=places, starts_at_ms=180000, ends_at_ms=270000, host_name="沈知行",
                            activity_type="hosted", host_agent_id="prof", status=status)
    return campus(agent_id="prof" if host else "li-mu", location_id=spot, tile=(slot.x, slot.y),
                  location_name=location.name, known_activities=(act,), **changes)


@pytest.mark.parametrize("host,status,now,trigger,hint", [
    (True, "waiting_host", 180000, "Reevaluation 关注活动变化 a", "等待你开讲 若现在开讲，用 JOIN_ACTIVITY 并附 message"),
    (True, "waiting_host", 188942, "刚结束对话", "若现在开讲，用 JOIN_ACTIVITY 并附 message"),
    (False, "not_started", 175000, "提前抵达", "尚不能正式听讲"),
    (False, "waiting_host", 181000, "刚完成停留", "尚不能正式听讲"),
    (False, "active", 200000, "刚抵达壁炉沙发", "已到参与地点，可用 JOIN_ACTIVITY 参加"),
])
def test_personal_wait_and_formal_join(host, status, now, trigger, hint):
    ctx = lecture(host, status, None if host else "auditorium-hearth", sim_time_ms=now, trigger_summary=trigger)
    decision = build_decision_request(ctx)
    plan = build_plan_request(ctx)
    assert "日程只记录意向" in plan.system_prompt and "message" not in plan.system_prompt
    assert hint not in plan.prompt and hint in decision.prompt and trigger in decision.prompt
    assert "主持 等待主持人" not in decision.prompt and "你已参加" not in decision.prompt
    assert "开始主持或参加（含听讲）必须用 JOIN_ACTIVITY" in decision.system_prompt
    assert "仅主持人可附 message" in decision.system_prompt and "首次开讲必填" in decision.system_prompt
    assert "WAIT 在当前位置进行个人行为" in decision.system_prompt
    assert "不能代替主持或参加校园活动" in decision.system_prompt
    assert "对话中只可回复或 MOVE 离开" in decision.system_prompt


def test_no_join_hint_when_blocked_already_joined_or_out_of_place():
    ctx = lecture(sim_time_ms=190000)
    closed = tuple(loc.model_copy(update={"is_open": False}) for loc in ctx.known_locations)
    conv = dict(conversation_id="c", partner_agent_id="friend", partner_name="朋友", turn=1, max_turns=4)
    moving = dict(action_id="move", from_location_id="x", to_location_id="y", started_at_ms=189000,
                  ends_at_ms=191000, segments=[dict(route_id="path", path=[dict(x=0, y=0), dict(x=1, y=0)],
                                                   duration_ms=2000)])
    joined = lecture(sim_time_ms=190000, ongoing_action=dict(action_id="join", type="JOIN_ACTIVITY",
                     activity_id="a", started_at_ms=185000, ends_at_ms=270000))
    for blocked in (joined, lecture(sim_time_ms=190000, spot="auditorium-stage"),
                    lecture(sim_time_ms=190000, current_action=moving),
                    lecture(sim_time_ms=190000, active_conversation=conv),
                    lecture(True, "waiting_host", sim_time_ms=190000, active_conversation=conv),
                    ctx.model_copy(update={"known_locations": closed}), ctx.model_copy(update={"tile": (0, 0)}),
                    ctx.model_copy(update={"sim_time_ms": 270000})):
        text = build_decision_request(blocked).prompt
        assert "若现在开讲" not in text and "可用 JOIN_ACTIVITY 参加" not in text
    assert "你已参加" in build_decision_request(joined).prompt
    waiting = lecture(sim_time_ms=190000, ongoing_action=dict(action_id="wait", type="WAIT",
                      description="听讲", started_at_ms=185000, ends_at_ms=270000))
    text = build_decision_request(waiting).prompt
    assert "WAIT 行为描述「听讲」" in text and "你已参加" not in text and "可用 JOIN_ACTIVITY 参加" in text


def test_overlapping_activities_keep_ids_without_repeating_rules():
    ctx = lecture(sim_time_ms=190000)
    acts = tuple(ctx.known_activities[0].model_copy(update={"activity_id": f"lecture-{i}"}) for i in range(20))
    req = build_decision_request(ctx.model_copy(update={"known_activities": acts}))
    assert req.prompt.count("可用 JOIN_ACTIVITY 参加") == 1
    assert all(f"lecture-{i} " in req.prompt for i in range(20))
    assert req.system_prompt.count("首次开讲必填") == 1
    legacy = build_decision_request(campus()).system_prompt
    assert "WAIT 在当前位置持续行动" in legacy and "参加同区域活动" in legacy


@pytest.mark.parametrize("action", ["WAIT", "JOIN_ACTIVITY"])
def test_compact_action_rules_and_continuation_example(action):
    ctx = lecture(sim_time_ms=190000)
    system = build_decision_request(ctx).system_prompt
    assert system.count("YYYY-MM-DDTHH:mm") == 1 and "until（绝对截止）二选一" in system
    assert "activity_kind=sleep" in system and "message 必须非空" in system
    assert "留给对方回复机会" in system and "end_conversation=true" in system
    assert "location_note" not in system
    assert "勿虚构他人回应、未获信息或未发生的活动" in system
    assert "continue_current" not in system
    ctx = lecture(sim_time_ms=190000, ongoing_action=dict(
        action_id="existing", type=action, started_at_ms=185000, ends_at_ms=270000,
        activity_id="a" if action == "JOIN_ACTIVITY" else None))
    system = build_decision_request(ctx).system_prompt
    example = '{"continue_current":true}'
    assert system.count(example) == 1 and "勿重发动作或时长" in system
    assert parse_llm_decision(example, ctx).proposal.continue_current == "existing"


@pytest.mark.asyncio
async def test_dialogue_dedup_preserves_sources_merged_stimuli_and_rating():
    message = "今晚一起去讨论吗？"
    summary = _build_trigger_summary("MessageDelivered", {"from_agent_id": "p", "message": message},
                                     {"p": {"name": "朋友"}}, {})
    memories = await MemoryRetriever().retrieve(
        run_id="test", agent_id="li-mu", sim_time_ms=190000, query_text="", trigger_event_id="evt-2",
        campus_day_ms=1440000, candidates=[
            CandidateMemory(f"m{i}", f"evt-{i}", 189000, i, "朋友对我说：" + message, 7, ("dialogue",))
            for i in range(3)])
    conv = dict(conversation_id="c", partner_agent_id="p", partner_name="朋友", turn=2, max_turns=4,
                history=[dict(speaker="朋友", message=message, source_event_id=f"evt-{i}") for i in (1, 2)])
    ctx = lecture(sim_time_ms=190000, active_conversation=conv, trigger_event_type="MessageDelivered",
                  trigger_event_id="evt-2", trigger_summary=summary + " 关注活动变化 a", retrieved_memories=memories)
    for request in (build_decision_request(ctx), build_plan_request(ctx)):
        text = request.prompt
        assert "收到朋友的消息 关注活动变化 a" in text
        assert text.count(message) == 3  # Two turns and an identical message from a different event.
        assert "m0" in text and "m1" in text and "m2 [新记忆] 见当前对话第2句" in text
        assert "evt-2" not in text
    assert all(m.content.endswith(message) for m in memories)
    result = parse_llm_decision(json.dumps(dict(action="TALK", target="p", message="好", end_conversation=True,
        memory_refs=["m2"], memory_importance_updates=[dict(memory_id="m2", importance=9)])), ctx)
    assert result.proposal.memory_refs == ("m2",) and result.proposal.end_conversation
    assert result.importance_updates[0].memory_id == "m2"


def test_dialogue_without_provenance_or_visible_turn_keeps_body():
    conv = dict(conversation_id="c", partner_agent_id="p", partner_name="朋友", turn=1, max_turns=4,
                history=[dict(speaker="朋友", message="迟到", source_event_id="same")])
    ctx = lecture(sim_time_ms=190000, active_conversation=conv, retrieved_memories=[
        dict(memory_id="m", sim_time_ms=189000, importance=7, content="朋友对我说：迟到")])
    assert build_decision_request(ctx).prompt.count("迟到") == 2
    # Make the turn too large for the budget, while the corresponding memory still fits.
    conv["history"][0]["speaker"] = "长" * 3000
    tight = lecture(sim_time_ms=190000, active_conversation=conv, max_input_tokens_per_call=1500,
                    retrieved_memories=[ctx.retrieved_memories[0].model_copy(update={"source_event_id": "same"})])
    req = build_decision_request(tight)
    assert "朋友对我说：迟到" in req.prompt and "见当前对话" not in req.prompt
    assert len(req.system_prompt + req.prompt) <= 1500 * 1.7


@pytest.mark.parametrize("preset", ["tsinghua17", "tsinghua17_hybrid"])
def test_clock_only_defaults_without_changing_snapshot(preset):
    cfg = default_v3_config(preset)
    assert cfg.pop("meal_hours") == {"breakfast": ["06:30", "09:00"], "lunch": ["11:00", "13:30"],
                                      "dinner": ["17:00", "19:30"]}
    before = deepcopy(cfg)
    assert meal_hours_for(cfg) == TSINGHUA_MEALS_V1
    assert validate_config(cfg) == cfg == before
    assert meal_hours_for({**cfg, "map_id": "campus-grid-v1"}) is None
    cfg.pop("campus_clock")
    assert meal_hours_for(cfg) is None
    assert "校园生活服务" not in build_decision_request(campus(campus_clock=None)).prompt


@pytest.mark.parametrize("times", [["6:00", "09:00"], ["24:00", "08:00"], ["08:60", "10:00"],
                                   ["12:00", "12:00"], ["23:00", "01:00"], ["10:00"], [1, "10:00"]])
def test_bad_hours(times):
    cfg = default_v3_config("tsinghua17")
    cfg["meal_hours"]["breakfast"] = times
    with pytest.raises(ConfigurationError):
        validate_config(cfg)


@pytest.mark.parametrize("at,expected", [(29_999, ""), (30_000, "早餐"), (180_000, ""),
                                         (300_000, "午餐"), (450_000, ""), (660_000, "晚餐"),
                                         (810_000, ""), (1_470_000, "早餐")])
def test_daily_windows(at, expected):
    ctx = campus(sim_time_ms=at)
    for build in (build_plan_request, build_decision_request):
        request = build(ctx)
        assert "日常生活需要" in request.system_prompt
        active = [l[:2] for l in request.prompt.splitlines() if "供应中" in l]
        assert active == ([expected] if expected else [])
        assert "dorm-washroom-sinks" in request.prompt and "个人住所" in request.prompt
        assert "canteen-counter" in request.prompt and "canteen-dining-tables" in request.prompt


@pytest.mark.parametrize("bed,sink", [
    ("dorm-301-beds", "dorm-washroom-sinks"),
    ("dorm-grad-201-bed", "dorm-washroom-sinks"),
    ("zhaolan-prof-1-bed", "zhaolan-prof-1-wash"),
])
def test_plan_wash_at_facility_and_move_before_wait(bed, sink):
    manifest = load_map_manifest("tsinghua-grid-v1")
    def at(key):
        spot = manifest.spot(key)
        slot = spot.effective_slots()[0]
        return campus(initial_location_id=bed, location_id=key, location_name=spot.name, tile=(slot.x, slot.y))

    plan = build_plan_request(at(bed))
    assert "日常生活需要、学习工作目标及已有约定，自主规划未来安排" in plan.system_prompt
    assert f"({sink})，洗漱日程的目标地点填此设施" in plan.prompt
    assert "activity_kind=wash" not in plan.prompt
    decision = build_decision_request(at(bed))
    assert "需要前往其他地点才能完成的行为，应先 MOVE，到达后再决定下一步行动" in decision.system_prompt
    assert f"({sink})，洗漱须先 MOVE 到此设施" in decision.prompt
    arrived = build_decision_request(at(sink))
    assert "已到洗漱设施，洗漱用 WAIT + activity_kind=wash" in arrived.prompt
    assert "洗漱须先 MOVE" not in arrived.prompt


def test_custom_hours_and_closed_facilities():
    cfg = default_v3_config("tsinghua17")
    cfg["meal_hours"]["lunch"] = ["10:55", "12:30"]
    ctx = campus(initial_location_id="zhaolan-prof-1-bed", meal_hours=meal_hours_for(validate_config(cfg)),
                 sim_time_ms=340000)
    text = build_decision_request(ctx).prompt
    service = text.split("【校园生活服务】")[1].split("【")[0]
    assert "午餐 10:55–12:30（供应中，剩余50分钟）" in service
    assert "zhaolan-prof-1-wash" in service and "zhaolan-prof-1-bed" in service
    closed = tuple(loc.model_copy(update={"is_open": False}) if loc.location_id in (
        "zhaolan-prof-1-wash", "canteen-counter") else loc for loc in ctx.known_locations
        if loc.location_id != "canteen-dining-tables")
    text = build_decision_request(ctx.model_copy(update={"known_locations": closed})).prompt
    assert "dorm-washroom-sinks" in text and "zhaolan-prof-1-wash" not in text
    assert "canteen-counter" not in text and "canteen-dining-tables" not in text and "供应中" not in text
    unavailable = tuple(loc for loc in closed if loc.location_id != "dorm-washroom-sinks")
    for build in (build_plan_request, build_decision_request):
        assert "洗漱设施" not in build(ctx.model_copy(update={"known_locations": unavailable})).prompt


@pytest.mark.parametrize("limit", [880, 1100, 8000])
def test_reading_order_and_budget(limit):
    memories = tuple(MemoryRefView(memory_id=f"event-{i}", sim_time_ms=1, importance=3,
                                   content="一段经历" * 15 + f"结尾{i}") for i in range(12))
    ctx = campus(retrieved_memories=memories, trigger_summary="角色到达", sim_time_ms=2000,
                 schedule=(RuleScheduleItem(schedule_id="due", target_location_id="canteen-counter",
                                            at_sim_time_ms=5000),),
                 known_activities=(KnownActivityView(activity_id="lecture", name="讲座",
                      location_id="auditorium-stage", location_name="讲台", starts_at_ms=9000, ends_at_ms=20000),))
    result = build_decision_request(ctx)
    assert "位置不会改变" in result.system_prompt and "保持清醒" in result.system_prompt
    assert "午睡" in result.system_prompt and "先 MOVE" in result.system_prompt
    keys = ["当前时空","我的身份","当前位置","当前状态","我的日程","校园生活服务","校园活动","可前往地点","相关记忆"]
    indices = [result.prompt.index(f"【{name}】") for name in keys]
    assert indices == sorted(indices)
    destinations = result.prompt[indices[-2]:indices[-1]]
    manifest = load_map_manifest(ctx.map_id)
    assert len(manifest.sectors) == 8
    assert all(zone.name in destinations.splitlines() for zone in manifest.sectors)
    assert all(spot.location_id in destinations for spot in manifest.spots)
    assert "区域通行时间矩阵" in build_plan_request(ctx).prompt
    assert "区域通行时间矩阵" not in result.prompt
    tight = ctx.model_copy(update={"max_input_tokens_per_call": limit,
                                   "arena_environment_info": ("长" * 16000,)})
    small = build_decision_request(tight)
    assert len(small.prompt) + len(small.system_prompt) <= int(limit * 1.7)
    assert "早餐" in small.prompt and "角色到达" in small.prompt and "due" in small.prompt
    assert "长" * 3 not in small.prompt
    for idx, memory in enumerate(memories):
        # At 880 the system protocol and mandatory facts leave room for fewer than four.
        if idx < (1 if limit == 880 else 4) or memory.memory_id in small.prompt:
            assert memory.content in small.prompt


def test_campus_static_env_kept_dynamic_notes_disabled_and_dialogue_guards():
    from app.domain.decisions import ActiveConversationView, NearbyAgentView
    from app.ports.model_gateway import InvalidModelOutput
    peers = (
        NearbyAgentView(agent_id="p-idle", name="王悦", status="idle", distance_tiles=1.0),
        NearbyAgentView(agent_id="p-talk", name="李沐", status="talking", distance_tiles=1.5),
        NearbyAgentView(agent_id="p-move", name="赵航", status="moving", distance_tiles=2.0),
        NearbyAgentView(agent_id="p-host", name="林夏", status="in_activity",
                        activity_description="正在主持，不可搭话", distance_tiles=2.0, hosting=True),
    )
    ctx = lecture(sim_time_ms=190000, nearby_agents=peers,
                  arena_environment_info=("[老馆公告栏] 秋季借阅开放至 22:00",),
                  nearby_notes=("[大礼堂] 赵航私人计划：等会回老馆",))
    prompt = build_decision_request(ctx).prompt
    assert "[老馆公告栏] 秋季借阅开放至 22:00" in prompt
    assert "赵航私人计划" not in prompt and "便签 " not in prompt
    assert "王悦(p-idle) 空闲（可搭话）" in prompt
    assert "李沐(p-talk) 正与他人交谈（不可搭话）" in prompt
    assert "赵航(p-move) 移动中（不可搭话）" in prompt
    assert "林夏(p-host) 主持中（不可搭话）" in prompt and prompt.count("不可搭话") == 3

    # Campus clock silently ignores agent-emitted location_note on WAIT & JOIN_ACTIVITY
    wait_p = parse_llm_decision(json.dumps(dict(
        action="WAIT", activity_kind="study", duration_minutes=20, location_note="我的私人待办")), ctx).proposal
    assert wait_p.location_note is None
    join_p = parse_llm_decision(json.dumps(dict(
        action="JOIN_ACTIVITY", target="a", location_note="活动私人待办")), ctx).proposal
    assert join_p.location_note is None

    # Turn 1 shields against accidental end_conversation=true so recipient gets a reply turn
    open_talk = parse_llm_decision(json.dumps(dict(
        action="TALK", target="p-idle", message="你也来听讲座啦？", end_conversation=True)), ctx).proposal
    assert open_talk.end_conversation is False

    # Talking peer is rejected at parser level (unless active conversation partner)
    with pytest.raises(InvalidModelOutput):
        parse_llm_decision(json.dumps(dict(action="TALK", target="p-talk", message="插句话")), ctx)

    # Turn 2+ preserves explicit end_conversation=true
    conv = ActiveConversationView(conversation_id="c1", partner_agent_id="p-talk", partner_name="李沐", turn=2, max_turns=4)
    in_conv = ctx.model_copy(update={"active_conversation": conv})
    assert "对方正等你回复" in build_decision_request(in_conv).prompt
    bye = parse_llm_decision(json.dumps(dict(
        action="TALK", target="p-talk", message="那回见啦！", end_conversation=True)), in_conv).proposal
    assert bye.end_conversation is True


def test_relationships_prompt_priority_nearby_annotation_and_validation():
    from app.domain.decisions import NearbyAgentView
    peers = (
        NearbyAgentView(agent_id="agent-wy", name="王悦", status="waiting",
                        activity_description="画速写", distance_tiles=1.5),
        NearbyAgentView(agent_id="agent-gz", name="顾泽", status="idle", distance_tiles=2.0),
        NearbyAgentView(agent_id="agent-zh", name="赵航", status="idle", distance_tiles=3.0),
    )
    # Supports resolved '姓名(agent_id)', bare agent_id, legacy Chinese name, and external key
    rels = {
        "王悦(agent-wy)": "301 室友兼摄影搭档",
        "agent-gz": "校刊副主编",
        "赵航": "同楼同学",
        "校外导师": "摄影指导",
    }
    ctx = lecture(sim_time_ms=190000, nearby_agents=peers, relationships=rels)
    prompt = build_decision_request(ctx).prompt
    assert "关系 王悦(agent-wy) 301 室友兼摄影搭档，顾泽(agent-gz) 校刊副主编，赵航 同楼同学，校外导师 摄影指导" in prompt
    assert "邻近 王悦(agent-wy) 停留中（可搭话） 关系:301 室友兼摄影搭档 画速写" in prompt
    assert "邻近 顾泽(agent-gz) 空闲（可搭话） 关系:校刊副主编" in prompt
    assert "邻近 赵航(agent-zh) 空闲（可搭话） 关系:同楼同学" in prompt

    # Validation enforces max 20 relationships and non-blank descriptions
    cfg = default_v3_config("tsinghua17_hybrid")
    cfg["agents"][0]["relationships"] = {"peer-1": "   "}
    with pytest.raises(ConfigurationError):
        validate_config(cfg)
    cfg["agents"][0]["relationships"] = {f"peer-{i}": "同学" for i in range(21)}
    with pytest.raises(ConfigurationError):
        validate_config(cfg)
    cfg["agents"][0]["relationships"] = {f"peer-{i}": "同学" for i in range(20)}
    assert len(validate_config(cfg)["agents"][0]["relationships"]) == 20


def test_aloud_talk_is_objective_bed_sleep_guarded_and_dates_explicit():
    from app.cognition.output_diagnostics import describe_output
    from app.domain.decisions import NearbyAgentView
    from app.ports.model_gateway import InvalidModelOutput

    manifest = load_map_manifest("tsinghua-grid-v1")
    desk = manifest.spot("dorm-301-desk")
    desk_slot = desk.effective_slots()[0]
    bed = manifest.spot("dorm-301-beds")
    bed_slot = bed.effective_slots()[0]
    peer = NearbyAgentView(agent_id="p-idle", name="王悦", status="idle", distance_tiles=1.5)

    away_ctx = campus(
        initial_location_id="dorm-301-beds",
        location_id="dorm-301-desk",
        location_name=desk.name,
        tile=(desk_slot.x, desk_slot.y),
        sim_time_ms=1440_000,  # 2026-09-08T06:00
        nearby_agents=(peer,),
    )
    dec = build_decision_request(away_ctx)
    plan = build_plan_request(away_ctx)

    # Objective aloud field description with zero scenario-specific birthday hints
    assert "aloud=true" in dec.system_prompt and "同区域清醒角色皆可听见" in dec.system_prompt
    for forbidden in ("生日", "派对", "庆生", "惊喜", "寿星"):
        assert forbidden not in dec.system_prompt and forbidden not in plan.system_prompt
    assert "（今天9月8日）" in dec.prompt
    assert "答应有时间地点的邀约顺手 add 进日程" in dec.system_prompt
    assert "明天/明晚" in dec.system_prompt

    # Bed guidance matches washroom pattern across planning / away / at-bed states
    assert "dorm-301-beds)，入睡日程填此床位" in plan.prompt
    assert "dorm-301-beds)，入睡须先 MOVE 到此床位" in dec.prompt
    at_bed_ctx = campus(
        initial_location_id="dorm-301-beds",
        location_id="dorm-301-beds",
        location_name=bed.name,
        tile=(bed_slot.x, bed_slot.y),
    )
    assert "已到床位，入睡用 WAIT + activity_kind=sleep" in build_decision_request(at_bed_ctx).prompt

    # TALK aloud boolean parsing (default False, explicit True preserved)
    priv = parse_llm_decision(json.dumps(dict(action="TALK", target="p-idle", message="私下聊一句")), away_ctx).proposal
    assert priv.aloud is False
    pub = parse_llm_decision(json.dumps(dict(action="TALK", target="p-idle", message="大家听我说", aloud=True)), away_ctx).proposal
    assert pub.aloud is True

    # Non-bed long sleep (>60m) is rejected & classified, while short nap (<=60m) and own-bed long sleep pass
    bad_raw = json.dumps(dict(action="WAIT", activity_kind="sleep", duration_minutes=420))
    with pytest.raises(InvalidModelOutput, match="long sleep requires own bed") as exc_info:
        parse_llm_decision(bad_raw, away_ctx)
    info, sample = describe_output(away_ctx, "decide", exc_info.value, bad_raw, "invalid_model_output")
    assert info["detail"] == "sleep_outside_bed" and sample["activity_kind"] == "sleep"

    nap = parse_llm_decision(json.dumps(dict(action="WAIT", activity_kind="sleep", duration_minutes=45)), away_ctx).proposal
    assert nap.activity_kind == "sleep"
    bed_sleep = parse_llm_decision(bad_raw, at_bed_ctx).proposal
    assert bed_sleep.activity_kind == "sleep"


def test_emoji_sanitization_default_fallbacks_and_talk_badge_isolation():
    from types import SimpleNamespace
    from app.application.replay_service import _agent_view as replay_agent_view
    from app.domain.decisions import NearbyAgentView
    from app.domain.replay_projector import ReplayWorldState
    from app.infrastructure.postgres.workbench import agent_view

    peer = NearbyAgentView(agent_id="p-idle", name="王悦", status="idle", distance_tiles=1.5)
    ctx = campus(nearby_agents=(peer,))
    assert "emoji（仅1个表情如💬☕📖）" in build_decision_request(ctx).system_prompt

    # 1. Pure dialogue text in emoji is stripped (TALK -> None so CampusWorld defaults to 💬; MOVE -> None)
    talk_prose = parse_llm_decision(json.dumps(dict(
        action="TALK", target="p-idle", message="9月8日七点见！", emoji="好的七点咖啡角见",
    )), ctx).proposal
    assert talk_prose.emoji is None

    # 2. Mixed emoji + dialogue extracts only the single leading emoji cluster; multi-emoji trims to one
    talk_mixed = parse_llm_decision(json.dumps(dict(
        action="TALK", target="p-idle", message="生日快乐", emoji="🎉生日快乐🎂",
    )), ctx).proposal
    assert talk_mixed.emoji == "🎉"
    zwj = parse_llm_decision(json.dumps(dict(
        action="WAIT", activity_kind="work", duration_minutes=20, emoji="🧑‍💻",
    )), ctx).proposal
    assert zwj.emoji == "🧑‍💻"

    # 3. WAIT under campus_clock falls back to an activity_kind default icon when emoji is prose or omitted
    wait_prose = parse_llm_decision(json.dumps(dict(
        action="WAIT", activity_kind="study", duration_minutes=20, emoji="正在认真复习高数",
    )), ctx).proposal
    assert wait_prose.emoji == "📖"
    wait_empty = parse_llm_decision(json.dumps(dict(
        action="WAIT", activity_kind="leisure", duration_minutes=20,
    )), ctx).proposal
    assert wait_empty.emoji == "☕"

    # 4. Live agent_view & replay_service never leak TALK message text into activity_description
    talk_row = SimpleNamespace(
        agent_id="li-mu", location_id="dorm-302-beds", position={"x": 10, "y": 20, "arena_id": "a"},
        action_id="act-1", action_type="TALK",
        action_payload={"emoji": "💬", "description": "9月8日晚上七点咖啡角见", "arena_id": "a"},
        action_started_at_ms=0, action_ends_at_ms=1500, plan_version=1, plan={}, state={}, activity_id=None,
    )
    view = agent_view(talk_row, {"agent_id": "li-mu", "name": "李沐"}, None, {}, 500, rule_enabled=True, campus=True)
    assert view.emoji == "💬" and view.activity_description is None

    replay_state = ReplayWorldState.from_config_snapshot("r1", default_v3_config("tsinghua17_hybrid"))
    ag = replay_state.agents["li-mu"]
    ag.action_id = "act-1"
    ag.action_type = "TALK"
    ag.action_payload = {"emoji": "💬", "description": "9月8日晚上七点咖啡角见", "arena_id": "a"}
    rview = replay_agent_view(replay_state, ag, {"agent_id": "li-mu", "name": "李沐"}, {}, 500, rule_enabled=True)
    assert rview.emoji == "💬" and rview.activity_description is None
