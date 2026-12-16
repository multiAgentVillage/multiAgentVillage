"""schema_version=3 configuration validation and v1/v2 compatibility tests."""
from copy import deepcopy

import pytest

from app.experiments.configuration import (
    ConfigurationError, default_config, default_v3_config,
    normalize_config, preserve_v3_schedule_ids, validate_config,
)


def test_default_v3_config_is_valid_and_excludes_tile_grids():
    cfg = default_v3_config()
    assert cfg["schema_version"] == 3
    assert cfg["map_id"] == "campus-grid-v1"
    assert cfg["simulation_mode"] == "rule"
    assert cfg["routes"] == []
    assert len(cfg["locations"]) == 26
    assert len(cfg["agents"]) == 8
    assert len(cfg["activities"]) == 1
    assert "collision_grid" not in cfg
    assert "arena_grid" not in cfg
    assert "tiled_map" not in cfg


def test_v3_accepts_hybrid_mode_custom_spot_subset_and_up_to_50_agents():
    cfg = default_v3_config()
    cfg["simulation_mode"] = "hybrid"
    cfg["locations"] = [loc for loc in cfg["locations"] if loc["location_id"] in {"library-desk-1", "library-desk-2"}]
    cfg["activities"] = []
    cfg["agents"] = [
        {
            "agent_id": f"agent-{idx}",
            "name": f"学生{idx}",
            "biography": "校园成员",
            "interests": ["读书"],
            "goals": ["交流"],
            "initial_location_id": "library-desk-1" if idx % 2 == 0 else "library-desk-2",
            "tier": "core" if idx < 8 else "background",
            "sprite_key": f"sprite-{idx % 10}",
            "initial_memories": ["今天图书馆二楼安静"],
            "relationships": {"agent-0": "同学"} if idx > 0 else {},
            "schedule": [],
        }
        for idx in range(25)
    ]
    validated = normalize_config("25人小镇", cfg)
    assert validated["name"] == "25人小镇"
    assert validated["simulation_mode"] == "hybrid"
    assert len(validated["agents"]) == 25
    assert validated["agents"][0]["tier"] == "core"
    assert validated["agents"][10]["tier"] == "background"


@pytest.mark.parametrize(("mutate", "expected_path"), [
    (lambda c: c.update(map_id="missing-map"), ["map_id"]),
    (lambda c: c.update(collision_grid=[[0]]), ["collision_grid"]),
    (lambda c: c.update(arena_grid=[[None]]), ["arena_grid"]),
    (lambda c: c.update(routes=[{
        "route_id": "r1", "from_location_id": "library-desk-1", "to_location_id": "library-desk-2",
        "path": [{"x": 0.0, "y": 0.0}, {"x": 1.0, "y": 1.0}], "duration_ms": 1000, "bidirectional": True,
    }]), ["routes"]),
    (lambda c: c["locations"][0].update(location_id="not-in-manifest"), ["locations", 0, "location_id"]),
    (lambda c: c["locations"][0]["position"].update(x=123.4), ["locations", 0, "position"]),
    (lambda c: c.update(agents=[]), ["agents"]),
    (lambda c: c["agents"][0].update(initial_memories=["   "]), ["agents", 0, "initial_memories", 0]),
    (lambda c: c["agents"][0].update(initial_memories=["a" * 301]), ["agents", 0, "initial_memories", 0]),
    (lambda c: c["agents"][0].update(initial_memories=["x"] * 21), ["agents", 0, "initial_memories"]),
    (lambda c: c.update(simulation_mode="autonomous"), ["simulation_mode"]),
])
def test_invalid_v3_configs_rejected_with_precise_error_paths(mutate, expected_path):
    cfg = default_v3_config()
    mutate(cfg)
    with pytest.raises(ConfigurationError) as exc:
        validate_config(cfg)
    assert exc.value.detail[0]["loc"] == ["body", "config", *expected_path]


def test_v3_rejects_more_than_50_agents():
    cfg = default_v3_config()
    base_agent = deepcopy(cfg["agents"][0])
    cfg["agents"] = [{**deepcopy(base_agent), "agent_id": f"a-{i}", "schedule": []} for i in range(51)]
    with pytest.raises(ConfigurationError) as exc:
        validate_config(cfg)
    assert exc.value.detail[0]["loc"] == ["body", "config", "agents"]


def test_v1_rejected_and_v2_compatibility_preserved():
    with pytest.raises(ConfigurationError) as exc:
        validate_config({"schema_version": 1})
    assert exc.value.detail[0]["loc"] == ["body", "config", "schema_version"]

    v2 = default_config()
    assert normalize_config("W2回归", v2)["schema_version"] == 2


def test_preserve_v3_schedule_ids_handles_retained_and_new_agents():
    previous = default_v3_config()
    edited = deepcopy(previous)
    edited["agents"][0]["schedule"].append({"at_sim_time_ms": 30000, "target_location_id": "library-desk-1"})
    new_agent = deepcopy(previous["agents"][1])
    new_agent["agent_id"] = "new-student"
    new_agent["schedule"] = [{"at_sim_time_ms": 12000, "target_location_id": "cafe-bar"}]
    edited["agents"].append(new_agent)

    preserved = preserve_v3_schedule_ids(edited, previous)
    assert preserved["agents"][0]["schedule"][0]["schedule_id"] == previous["agents"][0]["schedule"][0]["schedule_id"]
    assert preserved["agents"][0]["schedule"][1]["schedule_id"].startswith("schedule-")
    assert preserved["agents"][-1]["schedule"][0]["schedule_id"].startswith("schedule-")
