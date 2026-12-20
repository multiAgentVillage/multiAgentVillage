"""Phase 1 feedback: service information must never schedule or gate actions."""
from copy import deepcopy

import pytest

from app.cognition.prompts import build_decision_request, build_plan_request
from app.domain.campus_clock import TSINGHUA_MEALS_V1, meal_hours_for
from app.domain.configuration import ConfigurationError, default_v3_config, validate_config
from app.domain.decisions import KnownActivityView, KnownLocation, MemoryRefView, RuleScheduleItem
from app.domain.maps import load_map_manifest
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
