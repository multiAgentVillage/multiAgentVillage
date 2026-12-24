import json
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.application.command_processor import CommandProcessor, ProcessStatus
from app.application.player import PlayerRequest
from app.application.replay_service import project_state_to_run_view
from app.cognition.prompts import build_decision_prompts, parse_llm_decision
from app.domain.campus_clock import clock_for
from app.domain.activities import activity_view
from app.domain.campus_world import CampusWorld
from app.domain.commands import CompleteActionCommand, ProposeActionCommand
from app.domain.configuration import ConfigurationError, default_v3_config, validate_config
from app.domain.decisions import ActionProposal, DecisionContext, NearbyAgentView, PersonalContext
from app.domain.events import DomainEvent, EventType
from app.domain.maps import load_map_manifest
from app.domain.player import PLAYER_GRACE_MS, player_dialogue
from app.domain.replay_projector import ReplayWorldState
from app.domain.run_states import RunStatus
from app.domain.world_objects import perceived_objects, settings_for
from app.infrastructure.postgres import cognitive
from app.infrastructure.postgres.player_view import player_view
from app.infrastructure.postgres.repositories import RuntimeCommandCodec
from test_v3_migration import V3MemoryUow, V3Store


def config(preset="tsinghua17"):
    data = default_v3_config(preset)
    spawn = "dorm-303-beds" if preset.startswith("tsinghua17") else data["agents"][0]["initial_location_id"]
    data["agents"].append({
        "agent_id": "a-player", "tier": "player", "name": "我", "biography": "",
        "interests": [], "goals": [], "initial_location_id": spawn, "schedule": [],
    })
    data["world_objects"] = {"enabled": True, "enable_ai_reaction": False}
    return validate_config(data)


@pytest.fixture
def world():
    return make_world(config())


def make_world(data):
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


def test_player_cannot_host_but_can_play_without_ai_when_no_host_needed():
    data = config()
    data["activities"][0]["host_agent_id"] = "a-player"
    with pytest.raises(ConfigurationError, match="主持人"):
        validate_config(data)
    data["activities"] = []
    data["agents"] = data["agents"][-1:]
    assert validate_config(data)["agents"][0]["tier"] == "player"


def test_player_at_lecture_can_listen_but_not_interrupt_host(world):
    grid = load_map_manifest(world.config_snapshot["map_id"])
    lecture = world.activities["tsinghua-lecture"]
    host = "shen-zhixing"
    me = world.agents["a-player"]

    def place(actor, location_id):
        spot = grid.spot(location_id).effective_slots()[0]
        actor.position = grid.enrich_position(**grid.tile_center(spot.x, spot.y))
        actor.location_id = location_id

    def nearby():
        return player_view(world.config_snapshot, list(world.agents.values()),
                           world.world_objects, world.sim_time_ms).nearby

    world.advance_time(lecture.starts_at_ms)
    place(world.agents[host], "auditorium-stage")
    place(me, "auditorium-seats")
    assert world.validate(propose(world, "JOIN_ACTIVITY", lecture.activity_id)).reason == "invalid_target"
    place(me, "auditorium-stage")
    assert host in nearby()
    world.propose_action(propose(world, "JOIN_ACTIVITY", lecture.activity_id, aid=host,
                                 source="model", message="欢迎参加讲座"))
    assert host not in nearby()
    assert world.validate(propose(world, "TALK", host, message="你好")).reason == "target_busy"
    assert world.validate(propose(world, "JOIN_ACTIVITY", lecture.activity_id)).reason == "not_nearby"
    place(me, "auditorium-seats")
    world.propose_action(propose(world, "JOIN_ACTIVITY", lecture.activity_id))
    assert me.action_payload["activity_role"] == "participant"
    view = activity_view(world.config_snapshot, lecture, world.agents.values(), world.sim_time_ms)
    assert view["listener_agent_ids"] == [me.agent_id]
    world.advance_time(5000)
    events = world.propose_action(propose(world, "WAIT", aid=host, source="model", duration_ms=5000))
    assert events[-1].payload["reason"] == "host_left"
    assert not me.action_id and not me.activity_id
    assert world.validate(propose(world, "JOIN_ACTIVITY", lecture.activity_id)).reason == "invalid_target"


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
    # The fourth bed is three tiles from Tang Mo and outside Bai Lu's six-tile range.
    view = player_view(world.config_snapshot, list(world.agents.values()), world.world_objects, 0)
    assert "tang-mo" in view.nearby and "bai-lu" not in view.nearby
    ctx = DecisionContext(
        run_id="run", agent_id="tang-mo", agent_name="唐墨", run_epoch=1, agent_plan_version=0,
        visible_facts=(), model_allowed=False, player_id="a-player", trigger_event_type="AgentObserved",
        nearby_agents=(NearbyAgentView(agent_id="a-player", name="我", status="idle", distance_tiles=3),),
    )
    greeting = player_dialogue(ctx)
    assert greeting and greeting.action == "TALK"
    events = world.propose_action(propose(world, "TALK", "a-player", source="rule", aid="tang-mo",
                                          message=greeting.message))
    conv = world.agents["a-player"].state["active_conversation"]
    assert conv["locked_until_ms"] == world.agents["tang-mo"].action_ends_at_ms + PLAYER_GRACE_MS
    assert project(world, events).state["active_conversation"]["locked_until_ms"] == conv["locked_until_ms"]
    finish(world, "tang-mo")
    assert world.validate(propose(world, "WAIT", duration_ms=500)).reason == "actor_busy"
    world.propose_action(propose(world, "TALK", "tang-mo", message="你好", conversation_id=conv["conversation_id"]))
    finish(world)
    world.propose_action(propose(world, "TALK", "tang-mo", message="再见",
                                 conversation_id=conv["conversation_id"], end_conversation=True))
    finish(world)
    assert all(world.agents[aid].state["active_conversation"] is None for aid in ("a-player", "tang-mo"))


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


@pytest.mark.parametrize("preset,count", [("tsinghua17", 18), ("town25", 26)])
async def test_player_object_command_roundtrip_and_replay(preset, count):
    data = config(preset)
    store = V3Store()
    store.world = make_world(data)
    processor = CommandProcessor(lambda: V3MemoryUow(store), RuntimeCommandCodec())
    state = ReplayWorldState.from_config_snapshot("run", data)
    now = datetime.now(timezone.utc)
    header = SimpleNamespace(run_id="run", experiment_id="test", config_snapshot=data, name=data["name"],
                             created_at=now, updated_at=now, model_requests_used=0,
                             model_requests_reserved=0, max_model_requests=0)

    async def submit(intent):
        view = project_state_to_run_view(header, state, target_sim_time_ms=0)
        assert len(view.agents) == count
        me = next(a for a in view.agents if a.tier == "player")
        request = PlayerRequest(request_id=uuid4().hex, run_epoch=1, plan_version=me.plan_version,
                                sim_time_ms=0, intent=intent)
        live = view.model_copy(update={"status": RunStatus.RUNNING, "run_epoch": 1})
        store.inputs.append(request.command(live))
        result = await processor.process_next("run")
        assert result.status == ProcessStatus.APPLIED
        assert store.events == store.outbox
        for event in store.events[state.last_seq:]:
            state.apply_event(event)
        assert state.world_objects == store.world.world_objects
        assert state.agents[me.agent_id].plan_version == store.world.agents[me.agent_id].plan_version

    await submit({"action": "CREATE", "new_object": {"name": "信封", "visibility": "public"}})
    obj, = store.world.world_objects.values()
    placed = next(event for event in store.events if event.type == EventType.OBJECT_PLACED)
    assert placed.payload["agent_id"] == "a-player"
    assert obj.observed_by == ("a-player",)
    await submit({"action": "PICK_UP", "target": obj.object_id, "object_version": 1})
    view = project_state_to_run_view(header, state, target_sim_time_ms=0)
    assert view.player is None
    assert view.world_objects[0].holder_id == "a-player"
    assert next(a for a in view.agents if a.tier == "player").last_decision.source == "human"


async def test_player_object_memories_are_projected_without_an_ai_turn(monkeypatch):
    data = config("tsinghua17_hybrid")
    world = make_world(data)
    created = world.propose_action(propose(world, "PLACE", new_object={"name": "信封"}))
    obj, = world.world_objects.values()
    picked = world.propose_action(propose(world, "PICK_UP", obj.object_id, object_version=obj.version))
    events = [DomainEvent(event_id=f"evt-{seq}", seq=seq, **draft.model_dump())
              for seq, draft in enumerate([*created, *picked], 1)]
    assert any(e.type == EventType.DECISION_RECORDED and e.payload["source"] == "human" for e in events)
    memories = []

    async def remember(session, run, event):
        memories.append((event.type, event.payload.get("agent_id")))

    monkeypatch.setattr(cognitive, "ensure_event_memories", remember)
    # No decision job lookup or cognitive turn insert should be attempted for a player.
    await cognitive.project(SimpleNamespace(), SimpleNamespace(config_snapshot=data), events)
    assert (EventType.OBJECT_OBSERVED, "a-player") in memories
    assert (EventType.OBJECT_MOVED, "a-player") in memories


def test_clock_aware_ai_can_pick_up_a_player_created_room_object():
    data = config("tsinghua17_hybrid")
    data["world_objects"]["enable_ai_reaction"] = True
    world = make_world(data)
    world.propose_action(propose(world, "PLACE", new_object={"name": "学生证", "visibility": "room"}))
    actor = world.agents["tang-mo"]
    arena, tile = world._agent_arena_and_tile(actor)
    items = perceived_objects(world.world_objects, actor.agent_id, arena, tile, 6, map_id=data["map_id"])
    obj, = items
    ctx = DecisionContext(
        run_id="run", agent_id=actor.agent_id, agent_name="唐墨", run_epoch=1, agent_plan_version=0,
        visible_facts=(), model_allowed=True, simulation_mode="hybrid", player_id="a-player",
        campus_clock=clock_for(data), map_id=data["map_id"], arena_id=arena, tile=tile,
        object_settings=settings_for(data), world_objects=items, trigger_event_type="ObjectObserved",
        cognition=PersonalContext(),
    )
    system, prompt = build_decision_prompts(ctx)
    assert "PICK_UP" in system and obj.object_id in prompt
    response = json.dumps({"action": "PICK_UP", "target": obj.object_id})
    proposal = parse_llm_decision(response, ctx).proposal.model_copy(update={"observed_at_ms": 0})
    command = propose(world, "PICK_UP", obj.object_id, aid=actor.agent_id, source="model")
    world.propose_action(command.model_copy(update={"proposal": proposal}))
    assert world.world_objects[obj.object_id].holder_id == actor.agent_id
    assert actor.plan["next_evaluation_at_sim_time_ms"] == 1
