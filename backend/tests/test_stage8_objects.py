"""Stage 8 domain regression tests against the real grid, without a model or database."""
import asyncio
import json

import pytest
from pydantic import ValidationError

from app.cognition.perception import PerceptionService
from app.cognition.prompts import build_decision_prompts, parse_llm_decision
from app.domain.campus_world import CampusWorld
from app.domain.configuration import ConfigurationError, default_v3_config, validate_config
from app.domain.commands import PlaceObjectCommand, ProposeActionCommand, RemoveObjectCommand
from app.domain.decisions import ActionProposal, ActionType, DecisionContext
from app.domain.errors import CommandRejected
from app.domain.events import DomainEvent, EventType
from app.domain.maps import load_map_manifest
from app.domain.run_states import RunStatus
from app.domain.strategies import RuleDecisionStrategy
from app.domain.world import AgentRuntime
from app.domain.world_objects import dump_objects, load_objects, perceived_objects, settings_for, visible
from app.ports.model_gateway import InvalidModelOutput


@pytest.fixture(params=["tsinghua-grid-v1", "campus-grid-v1"])
def campus(request):
    grid = load_map_manifest(request.param)
    spot = grid.spots[0]
    other = next(s for s in grid.spots if s.arena_id != spot.arena_id)
    actors = {key: AgentRuntime(agent_id=key, position=grid.enrich_position(**grid.tile_center(
        s.tile.x, s.tile.y,
    ))) for key, s in (("a", spot), ("b", spot), ("c", other), ("d", spot))}
    actors["d"].action_type = "WAIT"
    actors["d"].action_payload = {"activity_kind": "sleep"}
    world = CampusWorld(
        run_id="r", status=RunStatus.RUNNING, sim_time_ms=0, run_epoch=1, last_seq=0,
        agent_ids=tuple(actors), agents=actors,
        config_snapshot={"schema_version": 3, "map_id": grid.map_id, "simulation_mode": "rule",
                         "world_objects": {"enabled": True}},
    )
    place = PlaceObjectCommand(
        command_id="drop", run_id="r", name="学生证", description="请送到图书馆",
        tile_x=spot.tile.x, tile_y=spot.tile.y,
    )
    return world, place


def act(world, aid, obj, action=ActionType.PICK_UP, hide=False):
    return ProposeActionCommand(
        command_id=f"proposal-{aid}-{obj.version}", run_id="r", run_epoch=1,
        agent_plan_version=world.agents[aid].plan_version, resource_revisions=(),
        expires_at_sim_time_ms=60000,
        proposal=ActionProposal(agent_id=aid, source="model", action=action, target=obj.object_id,
                                object_version=obj.version, summary="物体互动", hide=hide),
    )


def context(world, aid):
    arena, tile = world._agent_arena_and_tile(world.agents[aid])
    return DecisionContext(
        run_id="r", agent_id=aid, run_epoch=1, agent_plan_version=world.agents[aid].plan_version,
        visible_facts=(), model_allowed=True, arena_id=arena, tile=tile,
        object_settings=settings_for(world.config_snapshot),
        world_objects=perceived_objects(world.world_objects, aid, arena, tile, 6,
                                        map_id=world.config_snapshot["map_id"]),
    )


def event(draft, seq):
    return DomainEvent(**draft.model_dump(), seq=seq, event_id=f"e-{seq}")


def test_room_sleep_and_entry(campus):
    world, place = campus
    placed, *observations = place.execute(world)
    assert placed.type == EventType.OBJECT_PLACED
    assert [o.payload["agent_id"] for o in observations] == ["a", "b"]
    assert PerceptionService().visible_agents(event(observations[0], 2)) == ("a",)
    assert not context(world, "c").world_objects
    assert not world._scan_objects()
    world.agents["d"].action_type = None
    world.agents["c"].position = dict(world.agents["a"].position)
    world.advance_time(1)
    assert [d.payload["agent_id"] for d in world.consume_clock_events()] == ["c", "d"]
    assert not world._scan_objects()


def test_pickup_race_hide_and_remove(campus):
    world, place = campus
    place.execute(world)
    obj = next(iter(world.world_objects.values()))
    assert load_objects(dump_objects(world.world_objects)) == world.world_objects
    assert not world.validate(act(world, "c", obj)).allowed
    rival = act(world, "b", obj)
    act(world, "a", obj).execute(world)
    with pytest.raises(CommandRejected, match="stale_object"):
        rival.execute(world)
    held = world.world_objects[obj.object_id]
    assert held.holder_id == "a" and held.tile_x is None
    assert not context(world, "b").world_objects
    assert not world.validate(act(world, "b", held, ActionType.PLACE)).allowed
    remove = RemoveObjectCommand(command_id="remove", run_id="r", object_id=obj.object_id, version=2)
    with pytest.raises(CommandRejected, match="object_held"):
        remove.execute(world)
    act(world, "a", held, ActionType.PLACE, hide=True).execute(world)
    hidden = world.world_objects[obj.object_id]
    assert hidden.hidden and not hidden.holder_id and hidden.version == 3
    assert not visible(hidden, hidden.arena_id, (hidden.tile_x + 2, hidden.tile_y), 6)
    assert not world.validate(remove).allowed
    remove.model_copy(update={"version": 3}).execute(world)
    assert not world.world_objects


def test_fixed_and_invalid_inputs(campus):
    world, place = campus
    for invalid in ({"tile_x": 9999}, {"name": " "}, {"description": "x" * 241}):
        assert not world.validate(place.model_copy(update=invalid)).allowed
    world.status = RunStatus.PAUSED
    assert not world.validate(place).allowed
    world.status = RunStatus.RUNNING
    place.model_copy(update={"portable": False}).execute(world)
    obj = next(iter(world.world_objects.values()))
    assert not world.validate(act(world, "a", obj)).allowed
    with pytest.raises(ValidationError):
        ActionProposal(action="DESTROY", target=obj.object_id, agent_id="a", summary="x", source="model")


def test_prompt_rule_and_no_fabricated_target(campus):
    world, place = campus
    place.execute(world)
    ctx = context(world, "a")
    obj, = ctx.world_objects
    assert obj.object_id in build_decision_prompts(ctx)[1]
    assert obj.object_id not in build_decision_prompts(context(world, "c"))[1]
    response = json.dumps({"action": "PICK_UP", "target": obj.object_id})
    assert parse_llm_decision(response, ctx).proposal.object_version == 1
    with pytest.raises(InvalidModelOutput):
        parse_llm_decision(response, context(world, "c"))
    assert asyncio.run(RuleDecisionStrategy().decide(ctx)).action == ActionType.PICK_UP


def test_snapshot_and_event_replay(campus):
    world, place = campus
    initial = world.create_memento()
    replay = CampusWorld.from_memento(initial, read_only=True, config_snapshot=world.config_snapshot)
    assert not replay.world_objects
    with pytest.raises(CommandRejected, match="read_only_world"):
        place.execute(replay)
    drafts = list(place.execute(world))
    obj = next(iter(world.world_objects.values()))
    drafts.extend(act(world, "a", obj).execute(world))
    for seq, draft in enumerate(drafts, 1):
        replay.apply_event(event(draft, seq))
    assert replay.world_objects == world.world_objects
    restored = CampusWorld.from_memento(world.create_memento(), read_only=True)
    assert restored.world_objects == world.world_objects


def test_opt_in_and_empty_world_are_inert(campus):
    world, place = campus
    before = world.create_memento().state_hash
    normal = build_decision_prompts(context(world, "a"))
    assert "PICK_UP" not in normal[0]
    world.config_snapshot.pop("world_objects")
    assert build_decision_prompts(context(world, "a")) == normal
    with pytest.raises(CommandRejected, match="objects_disabled"):
        place.execute(world)
    assert not world._scan_objects()
    assert world.create_memento().state_hash == before
    assert not world.objects_dirty
    world.config_snapshot["world_objects"] = {"enabled": True, "enable_ai_reaction": False}
    assert [draft.type for draft in place.execute(world)] == [EventType.OBJECT_PLACED]
    assert not world._scan_objects()
    assert not context(world, "a").world_objects
    assert build_decision_prompts(context(world, "a")) == normal


def test_switched_permissions_are_authoritative(campus):
    world, place = campus
    flags = world.config_snapshot["world_objects"]
    flags.update(allow_user_placement=False)
    with pytest.raises(CommandRejected, match="placement_disabled"):
        place.execute(world)
    flags.update(allow_user_placement=True, max_objects=1, allow_agent_pickup=False)
    place.execute(world)
    obj, = world.world_objects.values()
    other = place.model_copy(update={"command_id": "other"})
    assert world.validate(other).reason == "object_limit"
    assert world.validate(act(world, "a", obj)).reason == "pickup_disabled"
    assert "PICK_UP" not in build_decision_prompts(context(world, "a"))[0]
    flags.update(allow_agent_pickup=True, allow_agent_hiding=False)
    act(world, "a", obj).execute(world)
    held, = world.world_objects.values()
    assert world.validate(act(world, "a", held, ActionType.PLACE, hide=True)).reason == "hiding_disabled"
    assert world.validate(act(world, "a", held, ActionType.PLACE)).allowed


@pytest.mark.parametrize("preset", ["town25", "tsinghua17"])
def test_template_opt_in_roundtrip(preset):
    config = default_v3_config(preset)
    assert "world_objects" not in validate_config(config)
    saved = validate_config({**config, "world_objects": {"enabled": True, "max_objects": 3}})
    assert settings_for(saved).enabled
    assert settings_for(saved).max_objects == 3
    assert validate_config(saved) == saved
    with pytest.raises(ConfigurationError):
        validate_config({**config, "world_objects": {"enabled": "true"}})
