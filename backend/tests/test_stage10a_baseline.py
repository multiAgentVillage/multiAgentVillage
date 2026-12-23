"""Frozen 70ad8ad controls. No network, model, or application settings required."""
import pytest

from app.cognition.memory import CandidateMemory, MemoryRetriever, build_query_text
from app.cognition.prompts import build_decision_request
from app.domain.decisions import ScheduleUpdate
from test_stage7_time_routine import World, context, waiting


def interference(count):
    day = context().campus_clock.duration(1440)
    now = day + 330000
    query = build_query_text(location_name="紫荆园食堂", arena_name="食堂", trigger_summary="刚抵达食堂",
                             nearby_agent_names=["李沐"], goals=["认真学习", "拓展友谊"], interests=["音乐", "运动"])
    promise = CandidateMemory("promise", "e0", now-day, 1, "我对李沐说：明天中午一起在紫荆园食堂吃饭。",
                              10, ("dialogue", "li-mu"))
    chat = [CandidateMemory(f"c{i}", f"e{i}", now-1000*i, 500-i, f"同学对我说：第{i}册课本在桌上。",
                            7, ("dialogue",)) for i in range(1, count+1)]
    walks = [CandidateMemory(f"m{i}", f"a{i}", now-1000*i, 600-i, "从A抵达B", 2, ("experience", "MOVE"))
             for i in range(4)]
    return dict(run_id="test", agent_id="a", sim_time_ms=now, query_text=query, campus_day_ms=day,
                candidates=[*walks, *chat, promise][:200]), promise


@pytest.mark.asyncio
@pytest.mark.parametrize("count,expected", [(7, True), (8, False), (250, False)])
async def test_legacy_promise_displacement(count, expected):
    params, promise = interference(count)
    memories = await MemoryRetriever().retrieve(**params)
    assert (promise.memory_id in {m.memory_id for m in memories}) == expected


def test_legacy_arrival_and_interruption():
    sim = World()
    actor = sim.world.agents["li-mu"]
    item = ScheduleUpdate(op="add", schedule_id="meal", target_location_id=actor.location_id,
                          at_sim_time_ms=1000, description="与同伴吃午餐")
    sim.propose(waiting(schedule_updates=[item], activity_kind="study", activity_description="复习力学"))
    sim.advance(2000)
    sim.propose(waiting(activity_kind="rest", activity_description="休息"))
    assert actor.plan["completed_schedule_ids"]
    assert "中断" in sim.memories[-1]["content"] and "复习力学" in sim.memories[-1]["content"]
    assert not any("meal" in m["topics"] for m in sim.memories)
    assert "复习力学" not in build_decision_request(context(sim_time_ms=2000)).prompt
