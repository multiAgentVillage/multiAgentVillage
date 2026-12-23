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
