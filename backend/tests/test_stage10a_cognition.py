"""Deterministic checks for cognitive inputs, prompt bounds and revision guards."""
import json
from types import SimpleNamespace

import pytest

from app.cognition.continuity import compact_request, parse_compact, estimate
from app.cognition.memory import MemoryRetriever
from app.cognition.prompts import build_decision_request, build_plan_request, parse_llm_decision
from app.domain.configuration import default_v3_config, validate_config, ConfigurationError
from app.domain.decisions import PersonalContext, PersonalNote, MemoryRefView
from app.infrastructure.postgres.budget import quota
from app.ports.model_gateway import InvalidModelOutput
from test_stage10a_baseline import interference
from test_stage7_time_routine import context


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [8, 250])
async def test_recall_with_personal_anchor(count):
    params, promise = interference(count)
    if count > 200:
        params["candidates"].append(promise)
    memories = await MemoryRetriever().retrieve(**params, long_ids=(promise.memory_id,))
    assert promise.memory_id in {m.memory_id for m in memories}
    assert len(memories) == 12 and all("experience" in m.topics for m in memories[:4])


def test_opt_in_and_legacy():
    cfg = default_v3_config("tsinghua17_hybrid")
    assert cfg["cognition"]["budget_days"] == 1
    for invalid in (0, -1, False, "2"):
        with pytest.raises(ConfigurationError):
            validate_config({**cfg, "cognition": {"budget_days": invalid}})
    cfg.pop("cognition")
    assert "cognition" not in validate_config(cfg)
    assert "cognition" not in default_v3_config("tsinghua17")


@pytest.mark.parametrize("days", [1, 2, 3])
@pytest.mark.parametrize("factor", [60, 77, 120])
def test_elapsed_day_quota(days, factor):
    cfg = default_v3_config("tsinghua17_hybrid")
    cfg["campus_clock"]["time_multiplier"] = factor
    cfg["cognition"]["budget_days"] = days
    run = SimpleNamespace(config_snapshot=cfg, max_model_requests=2000, model_requests_used=850,
                          model_requests_reserved=2, sim_time_ms=0)
    for day in range(1, days+2):
        run.sim_time_ms = -(-86_400_000*day//factor)-1
        assert quota(run)[0] == min(day, days)*2000//days
        run.sim_time_ms += 1
        assert quota(run)[0] == min(day+1, days)*2000//days


def source(i, peer="p"):
    return MemoryRefView(memory_id=f"m{i}", source_event_id=f"e{i}", sim_time_ms=i*100,
                         topics=("dialogue", peer), content=f"原话{i}", seq=i, importance=7)


def test_bounded_history_and_actual_refs():
    c = PersonalContext(turns=tuple((str(i), "我决定前去图书馆") for i in range(10)),
                        notes=(PersonalNote(item_id="g", kind="goal", text="完成演示"),))
    ctx = context(cognition=c, retrieved_memories=tuple(source(i) for i in range(15)))
    for req in (build_decision_request(ctx), build_plan_request(ctx)):
        assert len(req.history) == 4 and req.history[0][0] == "6"
        assert "完成演示" in req.prompt and all("图书馆" in s for _, s in req.history)
    parsed = parse_llm_decision(json.dumps({"action":"WAIT", "memory_refs":["m1","m14"],
        "memory_importance_updates":[{"memory_id":"m14","importance":9}]}), ctx)
    assert parsed.proposal.memory_refs == ("m1",) and not parsed.importance_updates


def test_reflection_provenance_and_revision():
    ctx = context(cognition=PersonalContext(evidence=(source(2), source(1))), sim_time_ms=300)
    req, shown, prior = compact_request(ctx)
    assert estimate(req.system_prompt + req.prompt) < 2400
    for kind, refs in [("fact", ["m1"]), ("impression", ["m1"]), ("insight", ["foreign"]),
                       ("lesson", ["future"]), ("impression", ["m1","m1"])]:
        with pytest.raises(InvalidModelOutput):
            parse_compact(json.dumps({"notes":[dict(kind=kind, peer="p", text="判断", refs=refs)]}), shown, prior)
    for i in range(10):
        item = dict(kind="impression", peer="p", text=f"可能喜欢讨论，观察{i}", refs=["m1", "m2"])
        if prior:
            item["id"] = next(iter(prior))
        note, marker = parse_compact(json.dumps({"notes":[item]}), shown, prior)
        assert note.refs == ("m1", "m2") and marker.seq == 2 and note.kind == "impression"
        prior[note.item_id] = note
    assert len(prior) == 1


def test_arrival_is_not_fulfilment_and_no_auto_acceptance():
    promise = PersonalNote(item_id="p", kind="promise", peer="peer", text="一起吃饭", at_ms=99)
    arrival = source(1).model_copy(update={"topics": ("experience","MOVE"),"content":"抵达食堂，完成"})
    ctx = context(cognition=PersonalContext(notes=(promise,)), retrieved_memories=(arrival,))
    for update in (dict(id="p", status="done", refs=["m1"]),
                   dict(kind="promise", text="对方邀请", at="2026-09-08T07:00")):
        result = parse_llm_decision(json.dumps(dict(action="WAIT", personal=[update])), ctx)
        assert not result.proposal.personal_notes


def test_promise_revision_and_untrusted_time():
    from app.cognition.continuity import personal_changes
    old = PersonalNote(item_id="p", kind="promise", peer="p", text="七点见", at_ms=60000, due_ms=50000, seq=1)
    ctx = context(cognition=PersonalContext(notes=(old,)), retrieved_memories=(source(1), source(2)))
    for phrase in ("好像七点能来？", "好，我尽量七点来。", "好，改天见。", "好，七点见吗？"):
        raw = dict(kind="promise", text=phrase, at="2026-09-07T07:00")
        action = SimpleNamespace(action="TALK", message=phrase, target="p")
        assert not personal_changes(ctx, action, [raw], {"m2"})
    action = SimpleNamespace(action="TALK", message="好，改到八点见。", target="p")
    change = dict(id="p", kind="promise", text="改到八点见", at="2026-09-07T08:00")
    new, = personal_changes(ctx, action, [change], {"m2"})
    assert new.item_id == old.item_id and new.due_ms == 110000
    for refs in (["foreign"], ["m1"], []):
        assert not personal_changes(ctx, action, [dict(id="p", status="cancelled", refs=refs)], {"m1", "m2"})
    cancelled, = personal_changes(ctx, action, [dict(id="p", status="cancelled", refs=["m2"])], {"m2"})
    assert cancelled.due_ms is None and cancelled.status == "cancelled"
    assert not personal_changes(ctx, action, [dict(id="p", status="done", refs=["m2"])], {"m2"})


@pytest.mark.asyncio
async def test_small_input_skips_model_and_urgent_messages_skip_compaction():
    from app.application.decision_service import DecisionService
    from app.cognition.llm_strategy import LLMDecisionStrategy
    c = PersonalContext(evidence=(source(2), source(1)))
    for trigger in ("Reminder", "MessageDelivered", "ActionRejected", "ScheduleDue", "ActionStarted"):
        assert compact_request(context(cognition=c, trigger_event_type=trigger)) is None
    attempts = []

    class Fake:
        async def generate(self, request):
            attempts.append(request)
            raise AssertionError("no requests expected")

    result = await DecisionService(LLMDecisionStrategy(Fake())).decide(
        context(cognition=c, max_input_tokens_per_call=300))
    assert result.source == "rule" and not attempts


@pytest.mark.parametrize("provider", ["deepseek", "openai", "qwen"])
@pytest.mark.asyncio
async def test_stateless_multi_provider_roles(provider):
    import httpx
    from app.infrastructure.providers.model import OpenAICompatibleProviderAdapter
    from app.infrastructure.providers.personal import PRESETS

    bodies = []

    def capture(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message":{"content":"{}"}}]})

    url, model = PRESETS[provider]
    async with httpx.AsyncClient(transport=httpx.MockTransport(capture)) as client:
        gateway = OpenAICompatibleProviderAdapter(base_url=url, api_key="fake", model=model, client=client,
                                                  provider_name=provider)
        for builder in (build_decision_request, build_plan_request):
            req = builder(context(cognition=PersonalContext(turns=(("旧刺激", "旧意向"),))))
            await gateway.generate(req)
            assert [m["role"] for m in bodies[-1]["messages"]] == ["system", "user", "assistant", "user"]
            assert bodies[-1]["messages"][-1]["content"] == req.prompt
            assert bodies[-1]["messages"][2]["content"] == "旧意向"


def test_old_sources_are_not_watermarks_and_model_control_suffix_is_not_a_command():
    from app.domain.decisions import NearbyAgentView
    belief = PersonalNote(item_id="opinion", kind="impression", peer="p", text="可能守约", refs=("m1","m2"))
    ctx = context(sim_time_ms=500, cognition=PersonalContext(notes=(belief,), evidence=(source(4), source(3))),
                  nearby_agents=(NearbyAgentView(agent_id="p", name="同学", status="idle", distance_tiles=1),),
                  retrieved_memories=(source(1), source(2)))
    req, shown, prior = compact_request(ctx)
    assert set(shown) == {"m1","m2","m3","m4"} and "旧原文" in req.prompt
    reply = dict(kind="impression", id="opinion", text="需要再确认", peer="p", refs=["m1", "m3"])
    item, cursor = parse_compact(json.dumps(dict(notes=[reply])), shown, prior)
    assert cursor.seq == 4 and cursor.refs == ("m4",) and item.item_id == belief.item_id
    action = parse_llm_decision(json.dumps(dict(action="TALK", target="p",
        message="我再核对一下。end_conversation=true")), ctx).proposal
    assert action.message == "我再核对一下。" and not action.end_conversation


def test_prompts_are_natural_and_non_defensive():
    from app.cognition import continuity, host_speech
    from app.domain.decisions import KnownActivityView
    from app.stage10a_pair import pair

    c = PersonalContext(
        notes=(PersonalNote(item_id="p1", kind="promise", peer="p", text="中午食堂见", at_ms=100),),
        evidence=(source(2), source(1)),
        interruption=source(1),
    )
    ctx = context(sim_time_ms=500, cognition=c)
    dec_req = build_decision_request(ctx)
    comp_req, _, _ = compact_request(ctx)
    a_cfg, _ = pair()

    forbidden = ("说明来源及不确定性", "保留不确定性", "履行待核实", "亲历和转述", "必须有新信息")
    for text in (continuity.GUIDE, dec_req.system_prompt, dec_req.prompt, comp_req.system_prompt,
                 host_speech.SYSTEM, json.dumps(a_cfg, ensure_ascii=False)):
        for phrase in forbidden:
            assert phrase not in text
    assert "自然" in dec_req.system_prompt and "可搭话" in dec_req.system_prompt
    assert "不同时段" in comp_req.system_prompt
    assert "明天/明晚" in comp_req.system_prompt
    assert "schedule_updates（op=add）" in dec_req.system_prompt


def test_promise_accepts_colloquial_confirmations_and_rejects_tentatives():
    from app.cognition.continuity import personal_changes
    ctx = context(cognition=PersonalContext(), retrieved_memories=(source(1),))
    for phrase in (
        "有空呀，9月8日晚上七点紫荆咖啡角我准时到！",
        "9月8日19:00我记着呢，肯定去！",
        "七点去！到时候见",
    ):
        action = SimpleNamespace(action="TALK", message=phrase, target="p")
        raw = [dict(kind="promise", text=phrase[:12], at="2026-09-08T19:00")]
        notes = personal_changes(ctx, action, raw, {"m1"})
        assert len(notes) == 1 and notes[0].kind == "promise"
    for phrase in (
        "九月八号晚上七点有空吗？",
        "我尽量七点去，不一定来得及",
        "七点不能去，不好意思",
    ):
        action = SimpleNamespace(action="TALK", message=phrase, target="p")
        raw = [dict(kind="promise", text=phrase[:10], at="2026-09-08T19:00")]
        assert not personal_changes(ctx, action, raw, {"m1"})


@pytest.mark.asyncio
async def test_cognitive_talk_history_interruption_expiry_and_observation_filter():
    from types import SimpleNamespace
    from sqlalchemy.dialects import postgresql
    from app.domain.events import EventType
    from app.infrastructure.postgres import cognitive

    compiled = []

    def record_stmt(stmt):
        c = stmt.compile(dialect=postgresql.dialect())
        compiled.append((str(c), dict(c.params)))

    class FakeSession:
        def __init__(self, *, interruption=None, resolved_seq=None):
            self.interruption = interruption
            self.resolved_seq = resolved_seq
            self.scalar_calls = 0

        async def get(self, model, key):
            return None

        async def scalar(self, stmt):
            record_stmt(stmt)
            self.scalar_calls += 1
            if self.scalar_calls == 1:
                return self.interruption
            if self.scalar_calls == 2 and self.interruption is not None:
                return self.resolved_seq
            return None

        async def scalars(self, stmt):
            record_stmt(stmt)
            return SimpleNamespace(all=lambda: [])

        async def execute(self, stmt):
            record_stmt(stmt)
            return SimpleNamespace(all=lambda: [])

    cfg = default_v3_config("tsinghua17_hybrid")
    a1, a2 = cfg["agents"][0], cfg["agents"][1]
    run = SimpleNamespace(run_id="r1", last_seq=50, sim_time_ms=10_000, config_snapshot=cfg)

    # 1. TALK DecisionRecorded projects partner name + utterance snippet instead of generic text
    talk_event = SimpleNamespace(
        run_id="r1", seq=10, event_id="ev-talk", sim_time_ms=1_000, causation_id="cmd-1",
        type=EventType.DECISION_RECORDED,
        payload={
            "agent_id": a1["agent_id"], "action": "TALK", "target": a2["agent_id"],
            "source": "model", "summary": "聊聊采光",
            "message": "中午要不要一起去食堂顺便看看那几张建筑速写？",
        },
    )
    sess = FakeSession()
    await cognitive.project(sess, run, [talk_event])
    assert any(
        isinstance(val, dict) and f"对{a2['name']}说「中午要不要一起去食堂顺便看看那几张建筑速写？」" in val.get("text", "")
        for _, params in compiled for val in params.values()
    )

    # 2. load_personal compiles observation exclusion + retires interruption on completion or >120 campus minutes
    intr = SimpleNamespace(seq=12, event_id="ev-i", sim_time_ms=5_000, data={"ref": "m-i", "text": "整理笔记"})
    res_active = await cognitive.load_personal(FakeSession(interruption=intr, resolved_seq=None), run, a1["agent_id"])
    assert res_active.interruption is not None and res_active.interruption.content == "整理笔记"
    assert any(["observation"] in params.values() for _, params in compiled)
    assert any("ActionCompleted" in params.values() for _, params in compiled)

    res_done = await cognitive.load_personal(FakeSession(interruption=intr, resolved_seq=20), run, a1["agent_id"])
    assert res_done.interruption is None

    later_run = SimpleNamespace(run_id="r1", last_seq=80, sim_time_ms=5_000 + 121_000, config_snapshot=cfg)
    res_stale = await cognitive.load_personal(FakeSession(interruption=intr, resolved_seq=None), later_run, a1["agent_id"])
    assert res_stale.interruption is None
