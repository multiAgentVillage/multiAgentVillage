"""Configuration validation is all-or-nothing and reports form field paths."""
from copy import deepcopy

import pytest

from app.domain.configuration import ConfigurationError, default_config, normalize_config, preserve_schedule_ids, validate_config
from app.infrastructure.postgres.experiments import creation_intent_hash


def test_fixed_template_is_detached_and_has_the_frozen_daily_schedule():
    first, second = default_config(), default_config()
    assert (len(first["locations"]), len(first["agents"]), len(first["activities"])) == (5, 8, 1)
    assert first["schema_version"] == 2 and first["seed"] == 7
    assert first["agents"][0]["initial_location_id"] == "teaching-building"
    assert first["agents"][0]["schedule"][0]["at_sim_time_ms"] == 5000
    route = next(item for item in first["routes"] if item["route_id"] == "teaching-activity")
    assert route["duration_ms"] == 10000
    assert route["path"] == [{"x": 100, "y": 100}, {"x": 350, "y": 60}, {"x": 600, "y": 100}]
    first["agents"][0]["name"] = "changed"
    assert second["agents"][0]["name"] == "陈宇"


@pytest.mark.parametrize(("change", "path"), [
    (lambda c: c.update(schema_version=1), ["schema_version"]),
    (lambda c: c["agents"].pop(), ["agents"]),
    (lambda c: c["locations"].pop(), ["locations"]),
    (lambda c: c["agents"][0].update(initial_location_id="missing"), ["agents", 0, "initial_location_id"]),
    (lambda c: c["agents"][0]["schedule"][0].update(target_location_id="missing"),
     ["agents", 0, "schedule", 0, "target_location_id"]),
    (lambda c: c["routes"][0].update(duration_ms=0), ["routes", 0, "duration_ms"]),
    (lambda c: c.update(routes=[]), ["routes"]),
    (lambda c: c["activities"][0].update(ends_at_ms=1), ["activities", 0, "ends_at_ms"]),
    (lambda c: c["agents"][1].update(agent_id=c["agents"][0]["agent_id"]), ["agents"]),
    (lambda c: c["routes"][0]["path"][0].update(x=2), ["routes", 0, "path"]),
])
def test_invalid_config_returns_precise_fields_without_mutating_input(change, path):
    config = default_config()
    change(config)
    original = deepcopy(config)
    with pytest.raises(ConfigurationError) as failure:
        validate_config(config)
    assert failure.value.detail[0]["loc"] == ["body", "config", *path]
    assert config == original


def test_schedule_sort_retains_identifiers_and_outer_name_is_authoritative():
    config = default_config()
    config["agents"][0]["schedule"] += [
        {"schedule_id": "early-b", "at_sim_time_ms": 0, "target_location_id": "library"},
        {"schedule_id": "early-a", "at_sim_time_ms": 0, "target_location_id": "library"},
    ]
    normalized = normalize_config("外层名称", config)
    assert normalized["name"] == "外层名称"
    assert [item["schedule_id"] for item in normalized["agents"][0]["schedule"]] == [
        "early-a", "early-b", "chen-yu-1",
    ]
    assert config["name"] != "外层名称"


def test_creation_hash_uses_raw_agent_ids_and_normalizes_only_config_name():
    config = default_config()
    same = deepcopy(config)
    same["name"] = "ignored inner name"
    assert creation_intent_hash("实验一", "外层", config) == creation_intent_hash("实验一", "外层", same)
    same["agents"][0]["agent_id"] = "new-temp-id"
    assert creation_intent_hash("实验一", "外层", config) != creation_intent_hash("实验一", "外层", same)


@pytest.mark.parametrize(("field", "mutate"), [
    ("locations", lambda c: c["locations"][0].update(name="另一个地点")),
    ("routes", lambda c: c["routes"][0].update(duration_ms=9000)),
    ("activities", lambda c: c["activities"][0].update(starts_at_ms=70000)),
])
def test_writes_reject_map_or_display_activity_changes(field, mutate):
    config = default_config()
    mutate(config)
    with pytest.raises(ConfigurationError) as failure:
        normalize_config("实验", config)
    assert failure.value.detail[0]["loc"] == ["body", "config", field]


def test_schedule_edit_retains_id_and_new_item_gets_an_authoritative_id():
    previous = default_config()
    changed = deepcopy(previous)
    changed["agents"][0]["schedule"][0].update(at_sim_time_ms=20000, target_location_id="library")
    changed["agents"][0]["schedule"].append({"at_sim_time_ms": 30000, "target_location_id": "dormitory"})
    generated = preserve_schedule_ids(changed, previous, new_id=lambda actor, index: f"generated-{actor}-{index}")
    assert generated["agents"][0]["schedule"][0]["schedule_id"] == "chen-yu-1"
    assert generated["agents"][0]["schedule"][1]["schedule_id"] == "generated-chen-yu-1"
    assert "schedule_id" not in changed["agents"][0]["schedule"][1]


@pytest.mark.parametrize("identifier", ["forged-schedule-id", "li-mu-1", None])
def test_schedule_edit_rejects_forged_or_silently_replaced_ids(identifier):
    previous = default_config()
    changed = deepcopy(previous)
    changed["agents"][0]["schedule"][0]["schedule_id"] = identifier
    with pytest.raises(ConfigurationError):
        preserve_schedule_ids(changed, previous)


def test_schedule_deletion_and_explicit_addition_after_deletion_are_allowed():
    previous = default_config()
    changed = deepcopy(previous)
    changed["agents"][0]["schedule"] = []
    deleted = preserve_schedule_ids(changed, previous)
    changed["agents"][0]["schedule"] = [{"at_sim_time_ms": 0, "target_location_id": "library"}]
    added = preserve_schedule_ids(changed, deleted)
    assert added["agents"][0]["schedule"][0]["schedule_id"].startswith("schedule-")
