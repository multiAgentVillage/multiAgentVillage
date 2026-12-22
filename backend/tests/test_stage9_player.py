from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.application.player import PlayerRequest
from app.domain.campus_world import CampusWorld
from app.domain.commands import CompleteActionCommand, ProposeActionCommand
from app.domain.configuration import ConfigurationError, default_v3_config, validate_config
from app.domain.decisions import ActionProposal, DecisionContext, NearbyAgentView
from app.domain.events import DomainEvent, EventType
from app.domain.maps import load_map_manifest
from app.domain.player import PLAYER_GRACE_MS, player_dialogue
from app.domain.replay_projector import ReplayWorldState
from app.domain.run_states import RunStatus
from app.infrastructure.postgres.player_view import player_view


def config():
    data = default_v3_config("tsinghua17")
    data["agents"].append({
        "agent_id": "a-player", "tier": "player", "name": "我", "biography": "",
        "interests": [], "goals": [], "initial_location_id": "dorm-303-beds", "schedule": [],
    })
    data["world_objects"] = {"enabled": True, "enable_ai_reaction": False}
    return validate_config(data)


@pytest.fixture
def world():
    data = config()
    initial = ReplayWorldState.from_config_snapshot("run", data)
    return CampusWorld(
        run_id="run", status=RunStatus.RUNNING, sim_time_ms=0, run_epoch=1, last_seq=0,
        agent_ids=tuple(initial.agents), agents=initial.agents, locations=initial.locations,
        activities=initial.activities, config_snapshot=data,
    )


def propose(w, action, target=None, *, aid="a-player", source="human", **kwargs):
    return ProposeActionCommand(
        command_id=uuid4().hex, run_id=w.run_id, run_epoch=w.run_epoch, resource_revisions=(),
        agent_plan_version=w.agents[aid].plan_version, expires_at_sim_time_ms=w.sim_time_ms + 20000,
        proposal=ActionProposal(agent_id=aid, source=source, action=action, target=target, summary="test", **kwargs),
    )


def finish(w, aid="a-player"):
    actor = w.agents[aid]
    w.advance_time(actor.action_ends_at_ms - w.sim_time_ms)
    return w.complete_action(CompleteActionCommand(
        command_id=uuid4().hex, run_id=w.run_id, run_epoch=w.run_epoch, agent_id=aid,
        action_id=actor.action_id, agent_plan_version=actor.plan_version, due_sim_time_ms=actor.action_ends_at_ms,
    ))


def project(w, drafts):
    state = ReplayWorldState.from_config_snapshot(w.run_id, w.config_snapshot)
    for seq, event in enumerate(drafts, 1):
        state.apply_event(DomainEvent(event_id=f"evt-{seq}", seq=seq, **event.model_dump()))
    return state.agents["a-player"]


def test_slot_ai_preservation_and_config(world):
    assert len(world.agents) == 18
    me = world.agents["a-player"]
    grid = load_map_manifest(world.config_snapshot["map_id"])
    slot = grid.spot("dorm-303-beds").effective_slots()[-1]
    assert (me.position["tile_x"], me.position["tile_y"]) == (slot.x, slot.y)
    baseline = ReplayWorldState.from_config_snapshot("run", default_v3_config("tsinghua17"))
    assert all(a.position == world.agents[key].position for key, a in baseline.agents.items())
    data = config()
    data["agents"].append({**data["agents"][-1], "agent_id": "second-player"})
    with pytest.raises(ConfigurationError):
        validate_config(data)


def test_actor_and_epoch_guards(world):
    assert world.validate(propose(world, "WAIT", aid="bai-lu")).reason == "invalid_actor"
    assert world.validate(propose(world, "WAIT", source="rule")).reason == "invalid_actor"
    assert world.validate(propose(world, "MOVE", target_tile=[9999, 9999])).reason == "invalid_target"
    command = propose(world, "WAIT", duration_ms=1000)
    assert world.validate(command.model_copy(update={"run_epoch": 0})).reason == "stale_epoch"
    world.propose_action(command)
    assert world.validate(command).reason == "stale_plan"
    world.status = RunStatus.PAUSED
    assert world.validate(command).reason == "invalid_run_state"


def test_free_walk_replay_and_redirect(world):
    grid = load_map_manifest(world.config_snapshot["map_id"])
    me = world.agents["a-player"]
    x, y = me.position["tile_x"], me.position["tile_y"]
    goals = [(xx, yy) for xx in range(x - 4, x + 5) for yy in range(y - 4, y + 5)
             if grid.is_walkable(xx, yy) and not world._tile_location(grid, (xx, yy))
             and world.validate(propose(world, "MOVE", target_tile=[xx, yy])).allowed]
    assert len(goals) >= 2
    events = world.propose_action(propose(world, "MOVE", target_tile=goals[0]))
    world.advance_time(1)
    events += world.propose_action(propose(world, "MOVE", target_tile=goals[1]))
    events += finish(world)
    assert me.location_id is None and (me.position["tile_x"], me.position["tile_y"]) == goals[1]
    restored = project(world, events)
    assert restored.position == me.position and restored.location_id is None
    assert restored.plan["last_decision"]["source"] == "human"
    assert restored.plan_version == me.plan_version


def test_greeting_reply_end_and_lease(world):
    ctx = DecisionContext(
        run_id="run", agent_id="bai-lu", agent_name="白露", run_epoch=1, agent_plan_version=0,
        visible_facts=(), model_allowed=False, player_id="a-player", trigger_event_type="AgentObserved",
        nearby_agents=(NearbyAgentView(agent_id="a-player", name="我", status="idle", distance_tiles=1),),
    )
    greeting = player_dialogue(ctx)
    assert greeting and greeting.action == "TALK"
    events = world.propose_action(propose(world, "TALK", "a-player", source="rule", aid="bai-lu",
                                          message=greeting.message))
    conv = world.agents["a-player"].state["active_conversation"]
    assert conv["locked_until_ms"] == world.agents["bai-lu"].action_ends_at_ms + PLAYER_GRACE_MS
    assert project(world, events).state["active_conversation"]["locked_until_ms"] == conv["locked_until_ms"]
    finish(world, "bai-lu")
    assert world.validate(propose(world, "WAIT", duration_ms=500)).reason == "actor_busy"
    world.propose_action(propose(world, "TALK", "bai-lu", message="你好", conversation_id=conv["conversation_id"]))
    finish(world)
    world.propose_action(propose(world, "TALK", "bai-lu", message="再见",
                                 conversation_id=conv["conversation_id"], end_conversation=True))
    finish(world)
    assert all(world.agents[aid].state["active_conversation"] is None for aid in ("a-player", "bai-lu"))


def test_object_interaction_without_ai_and_version_guard(world):
    events = world.propose_action(propose(world, "PLACE", new_object={"name": "信封"}))
    assert any(e.type == EventType.OBJECT_OBSERVED for e in events)
    obj = next(iter(world.world_objects.values()))
    view = player_view(world.config_snapshot, list(world.agents.values()), world.world_objects, 0)
    assert view.pickup == (obj.object_id,)
    world.propose_action(propose(world, "PICK_UP", obj.object_id, object_version=obj.version))
    assert world.validate(propose(world, "PLACE", obj.object_id, object_version=obj.version)).reason == "stale_object"
    held = world.world_objects[obj.object_id]
    world.propose_action(propose(world, "PLACE", held.object_id, object_version=held.version, hide=True))
    assert world.world_objects[obj.object_id].hidden


def test_transport_binds_player_and_rejects_forged_fields():
    data = dict(request_id="req", sim_time_ms=100, run_epoch=3, plan_version=5)
    move = {"action": "MOVE", "target_tile": [2, 3]}
    for extra in ({"source": "rule"}, {"agent_id": "someone"}, {"target_tile": [True, 0]}):
        with pytest.raises(ValidationError):
            PlayerRequest(**data, intent={**move, **extra})
    body = PlayerRequest(**data, intent=move)
    state = SimpleNamespace(run_id="run", run_epoch=3, sim_time_ms=101, status=RunStatus.RUNNING,
                            agents=[SimpleNamespace(agent_id="bound", tier="player", plan_version=5)])
    proposal = body.command(state).payload["proposal"]
    assert proposal["agent_id"] == "bound" and proposal["source"] == "human"
    state.agents = []
    with pytest.raises(ValueError):
        body.command(state)
