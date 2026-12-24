"""Offline unit, domain, prompt & HTTP contract tests for Stage 6 (tsinghua-grid-v1)."""
from __future__ import annotations

import ast
from collections import deque
from copy import deepcopy
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from app.api.experiments import experiments
from app.api.main import create_app
from app.application.experiments import ExperimentService
from app.application.replay_service import project_state_to_run_view
from app.cognition.prompts import build_decision_prompts, build_plan_prompts
from app.domain.campus_world import CampusWorld
from app.domain.commands import (
    CommandKind,
    CompleteActionCommand,
    ProposeActionCommand,
    StartRunCommand,
    StopRunCommand,
    ValidateConfigCommand,
)
from app.domain.configuration import default_v3_config
from app.domain.decisions import (
    ActionProposal,
    ActionType,
    CurrentMoveAction,
    DecisionContext,
    KnownActivityView,
    KnownLocation,
    MemoryRefView,
    NearbyAgentView,
    RuleScheduleItem,
)
from app.domain.events import DomainEvent, EventType
from app.domain.maps import (
    assign_initial_agent_positions,
    get_map_public_view,
    list_maps,
    load_map_manifest,
)
from app.domain.movement import grid_astar, grid_route, redirect_grid_route
from app.domain.replay_projector import DEFAULT_REPLAY_PROJECTOR, ReplayWorldState
from app.domain.run_states import RunStatus
from app.domain.world import ExecutionContext
from app.infrastructure.postgres.models import COMMAND_TYPES, EVENT_TYPES
from app.infrastructure.postgres.replay import ReplayRunHeader


class _DummyExperimentStore:
    async def list(self):
        raise NotImplementedError

    async def get(self, experiment_id):
        raise NotImplementedError

    async def create(self, experiment_id, name, config):
        raise NotImplementedError

    async def replace(self, experiment_id, name, config):
        raise NotImplementedError


def _drafts_to_events(world: CampusWorld, drafts, *, start_seq: int) -> list[DomainEvent]:
    events: list[DomainEvent] = []
    seq = start_seq
    for draft in drafts:
        seq += 1
        events.append(DomainEvent(**draft.model_dump(), event_id=f"evt-{seq}", seq=seq))
    world.last_seq = seq
    return events


def _make_world(preset: str, run_id: str = "run-stage6", *, legacy=False) -> tuple[CampusWorld, dict]:
    config = default_v3_config(preset=preset)
    if legacy:
        config.pop("campus_clock")
        config.pop("cognition", None)
        for activity in config["activities"]:
            for key in ("activity_type", "host_agent_id", "participant_location_ids", "description"):
                activity.pop(key, None)
        config["budget"]["max_model_requests"] = 1200
        next(a for a in config["agents"] if a["agent_id"] == "chen-yu")["initial_location_id"] = "dorm-grad-201-study"
    initial = ReplayWorldState.from_config_snapshot(run_id, config)
    world = CampusWorld(
        run_id=run_id,
        status=RunStatus.DRAFT,
        sim_time_ms=0,
        run_epoch=0,
        last_seq=0,
        agent_ids=tuple(sorted(initial.agents)),
        config_snapshot=config,
        agents=deepcopy(initial.agents),
        locations=deepcopy(initial.locations),
        activities=deepcopy(initial.activities),
    )
    return world, config


@pytest_asyncio.fixture
async def client():
    app = create_app(start_consumers=False)
    app.dependency_overrides[experiments] = lambda: ExperimentService(_DummyExperimentStore())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def test_maps_and_tsinghua_templates_http_contract(client):
    listing = await client.get("/maps")
    assert listing.status_code == 200
    map_ids = {item["map_id"] for item in listing.json()["items"]}
    assert {"campus-grid-v1", "tsinghua-grid-v1"}.issubset(map_ids)

    detail = await client.get("/maps/tsinghua-grid-v1")
    assert detail.status_code == 200
    body = detail.json()
    assert (body["width_tiles"], body["height_tiles"], body["tile_size_px"]) == (84, 56, 32)
    assert body["ms_per_tile"] == 280
    assert body["tiled_map_url"] == "/maps/tsinghua-grid-v1/tiled.json"
    assert len(body["sectors"]) == 8
    assert len(body["arenas"]) == 22
    assert len(body["spots"]) == 54
    assert "collision_grid" not in body
    assert "arena_grid" not in body
    assert sum(len(spot.get("slots", [])) for spot in body["spots"]) == 259
    assert sum(1 for spot in body["spots"] if spot.get("info_text")) == 13

    for preset_name, expected_mode, expected_budget in (
        ("tsinghua17_hybrid", "hybrid", 2000),
        ("tsinghua17", "rule", 0),
    ):
        resp = await client.get(f"/templates/campus-v3?preset={preset_name}")
        assert resp.status_code == 200
        cfg = resp.json()["config"]
        assert cfg["schema_version"] == 3
        assert cfg["map_id"] == "tsinghua-grid-v1"
        assert cfg["simulation_mode"] == expected_mode
        assert cfg["budget"]["max_model_requests"] == expected_budget
        assert cfg["budget"]["max_input_tokens_per_call"] == 8000
        assert len(cfg["agents"]) == 17
        assert all(agent["tier"] == "core" for agent in cfg["agents"])
        assert len(cfg["locations"]) == 54
        assert len(cfg["activities"]) == 4


def test_tsinghua_manifest_tiled_sync_and_259_on_furniture_slots():
    summaries = list_maps()
    assert any(item.map_id == "tsinghua-grid-v1" for item in summaries)

    manifest = load_map_manifest("tsinghua-grid-v1")
    assert (manifest.width_tiles, manifest.height_tiles, manifest.tile_size_px) == (84, 56, 32)
    assert len(manifest.sectors) == 8
    assert len(manifest.arenas) == 22
    assert len(manifest.spots) == 54

    public_view = get_map_public_view("tsinghua-grid-v1").model_dump(mode="json")
    assert "collision_grid" not in public_view
    assert "arena_grid" not in public_view

    # Sync check against frontend Tiled JSON
    tiled_path = Path(__file__).resolve().parents[2] / "frontend" / "public" / "maps" / "tsinghua-grid-v1" / "tiled.json"
    tiled = json.loads(tiled_path.read_text(encoding="utf-8"))
    assert (tiled["width"], tiled["height"], tiled["tilewidth"], tiled["tileheight"]) == (84, 56, 32, 32)
    collision_layer = next(layer for layer in tiled["layers"] if layer["name"] == "collision")
    for y in range(56):
        for x in range(84):
            tiled_blocked = 1 if collision_layer["data"][y * 84 + x] != 0 else 0
            assert tiled_blocked == manifest.collision_grid[y][x]
    spots_layer = next(layer for layer in tiled["layers"] if layer["name"] == "spots")
    assert {obj["name"] for obj in spots_layer["objects"]} == {spot.location_id for spot in manifest.spots}

    furniture = next(layer["data"] for layer in tiled["layers"] if layer["name"] == "furniture")
    for spot in manifest.spots:
        if spot.location_id in {"old-lib-desks", "old-lib-carrel-desks", "auditorium-seats",
                                "canteen-dining-tables", "xuetang-desks", "xuetang-seminar-table",
                                "lotus-shore-bench", "plaza-benches"}:
            assert all(furniture[s.y * 84 + s.x] in (28, 29, 30) for s in spot.slots)
        if spot.location_id.endswith(("-bed", "-beds")):
            for slot in spot.slots:
                # Two horizontal beds in 302 have pillows to the left and right.
                x, y = {(66, 7): (65, 7), (71, 7): (72, 7)}.get(
                    (slot.x, slot.y), (slot.x, slot.y - 1),
                )
                assert manifest.collision_grid[y][x] == 1
                assert furniture[slot.y * 84 + slot.x] == 20
    assert sum(len(s.slots) for s in manifest.spots if s.sector_id == "zijing-dorm") == 61

    # All 259 slots must be in-bounds, walkable, matching arena_id, globally disjoint, and 4-neighbor reachable
    all_slots: list[tuple[int, int]] = []
    seen_global: set[tuple[int, int]] = set()
    for spot in manifest.spots:
        assert len(spot.slots) >= 1
        for slot in spot.slots:
            coord = (slot.x, slot.y)
            assert manifest.is_walkable(*coord), f"{spot.location_id} slot {coord} blocked"
            assert manifest.arena_at(*coord) == spot.arena_id
            assert coord not in seen_global, f"Duplicate global slot {coord} on {spot.location_id}"
            seen_global.add(coord)
            all_slots.append(coord)
    assert len(all_slots) == 259

    # Single-source BFS from great-lawn-center verifies all 259 slots & 54 spots are mutually connected
    anchor = manifest.spot("great-lawn-center")
    assert anchor is not None
    start = (anchor.tile.x, anchor.tile.y)
    visited = {start}
    queue = deque([start])
    while queue:
        cx, cy = queue.popleft()
        for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            nx, ny = cx + dx, cy + dy
            if (nx, ny) not in visited and manifest.is_walkable(nx, ny):
                visited.add((nx, ny))
                if (nx, ny) not in manifest.furniture_tiles:
                    queue.append((nx, ny))
    for coord in all_slots:
        assert coord in visited, f"Slot {coord} unreachable from great-lawn-center"

    # Verify ON-bed slots (bed bodies walkable, bed headboards remain blocked)
    dorm303 = manifest.spot("dorm-303-beds")
    assert dorm303 is not None
    assert [(s.x, s.y) for s in dorm303.slots] == [(74, 4), (76, 4), (80, 4), (80, 7)]
    assert manifest.is_walkable(74, 4) and manifest.is_walkable(80, 7)
    assert not manifest.is_walkable(74, 3)  # headboard stays blocked
    assert not manifest.is_walkable(80, 6)  # headboard stays blocked


def test_soft_slot_allocator_priority_degradation_anti_jitter_and_legacy_fallback():
    world, _ = _make_world("tsinghua17_hybrid", "run-soft-slots")
    manifest = load_map_manifest("tsinghua-grid-v1")
    world.set_execution_context(ExecutionContext("cmd-init", "corr-1"))
    _drafts_to_events(world, world.validate_config(ValidateConfigCommand(command_id="cmd-init", run_id=world.run_id)), start_seq=0)
    _drafts_to_events(world, world.start_run(StartRunCommand(command_id="cmd-start", run_id=world.run_id)), start_seq=world.last_seq)

    # Target spot with 3 slots: dorm-bulletin -> [(63, 21), (64, 21), (65, 21)]
    target_id = "dorm-bulletin"
    target_spot = manifest.spot(target_id)
    assert target_spot is not None and len(target_spot.slots) == 3
    slot0, slot1, slot2 = [(s.x, s.y) for s in target_spot.slots]

    # Place agent A stationary on slot0
    a_id, b_id, c_id, d_id = "zhou-ning", "chen-yu", "lin-xia", "sun-ke"
    world.agents[a_id].location_id = target_id
    world.agents[a_id].position = manifest.enrich_position(*manifest.tile_center(*slot0).values())
    rev = (target_id, world.locations[target_id].resource_version)

    # Agent B moves to dorm-bulletin -> must NOT pick occupied slot0
    cmd_b = ProposeActionCommand(
        command_id="cmd-b",
        run_id=world.run_id,
        run_epoch=world.run_epoch,
        agent_plan_version=world.agents[b_id].plan_version,
        expires_at_sim_time_ms=10000,
        resource_revisions=(rev,),
        proposal=ActionProposal(agent_id=b_id, action=ActionType.MOVE, target=target_id, source="model", summary="看公告"),
    )
    world.set_execution_context(ExecutionContext("cmd-b", "corr-b"))
    drafts_b = world.propose_action(cmd_b)
    _drafts_to_events(world, drafts_b, start_seq=world.last_seq)
    end_b = world.agents[b_id].action_payload["segments"][-1]["path"][-1]
    tile_b = manifest.pixel_to_tile(end_b["x"], end_b["y"])
    assert tile_b in (slot1, slot2)

    # Agent C moves to dorm-bulletin -> must pick the remaining unoccupied & unreserved slot
    cmd_c = ProposeActionCommand(
        command_id="cmd-c",
        run_id=world.run_id,
        run_epoch=world.run_epoch,
        agent_plan_version=world.agents[c_id].plan_version,
        expires_at_sim_time_ms=10000,
        resource_revisions=(rev,),
        proposal=ActionProposal(agent_id=c_id, action=ActionType.MOVE, target=target_id, source="model", summary="看公告"),
    )
    world.set_execution_context(ExecutionContext("cmd-c", "corr-c"))
    drafts_c = world.propose_action(cmd_c)
    _drafts_to_events(world, drafts_c, start_seq=world.last_seq)
    end_c = world.agents[c_id].action_payload["segments"][-1]["path"][-1]
    tile_c = manifest.pixel_to_tile(end_c["x"], end_c["y"])
    assert tile_c in (slot1, slot2) and tile_c != tile_b

    # All 3 slots now have load=1; 4th agent D MUST still succeed via soft degradation (never rejected)
    cmd_d = ProposeActionCommand(
        command_id="cmd-d",
        run_id=world.run_id,
        run_epoch=world.run_epoch,
        agent_plan_version=world.agents[d_id].plan_version,
        expires_at_sim_time_ms=10000,
        resource_revisions=(rev,),
        proposal=ActionProposal(agent_id=d_id, action=ActionType.MOVE, target=target_id, source="model", summary="也来看公告"),
    )
    world.set_execution_context(ExecutionContext("cmd-d", "corr-d"))
    drafts_d = world.propose_action(cmd_d)
    _drafts_to_events(world, drafts_d, start_seq=world.last_seq)
    end_d = world.agents[d_id].action_payload["segments"][-1]["path"][-1]
    tile_d = manifest.pixel_to_tile(end_d["x"], end_d["y"])
    assert tile_d in (slot0, slot1, slot2)

    # Anti-jitter: same-destination MOVE while already moving keeps exact action_id & segments
    prev_action_id = world.agents[b_id].action_id
    prev_segments = deepcopy(world.agents[b_id].action_payload["segments"])
    cmd_b_same = ProposeActionCommand(
        command_id="cmd-b-same",
        run_id=world.run_id,
        run_epoch=world.run_epoch,
        agent_plan_version=world.agents[b_id].plan_version,
        expires_at_sim_time_ms=10000,
        resource_revisions=(rev,),
        proposal=ActionProposal(agent_id=b_id, action=ActionType.MOVE, target=target_id, source="model", summary="继续前往"),
    )
    world.set_execution_context(ExecutionContext("cmd-b-same", "corr-b2"))
    world.propose_action(cmd_b_same)
    assert world.agents[b_id].action_id == prev_action_id
    assert world.agents[b_id].action_payload["segments"] == prev_segments

    # redirect_grid_route at sim_time_ms >= ends_at_ms starts from actual allocated slot (not spot.tile)
    action_b = world.agents[b_id].current_action()
    redirected = redirect_grid_route(
        manifest,
        action_b,
        action_b["ends_at_ms"] + 50,
        "dorm-lobby-lounge",
        target_tile=(65, 22),
    )
    assert redirected is not None and len(redirected) == 1
    assert redirected[0]["path"][0] == manifest.tile_center(*tile_b)
    assert redirected[0]["path"][-1] == manifest.tile_center(65, 22)

    # Legacy campus-grid-v1 (empty slots) seamlessly degrades to spot.tile
    legacy_manifest = load_map_manifest("campus-grid-v1")
    legacy_spot = legacy_manifest.spot("library-desk-1")
    assert legacy_spot is not None and legacy_spot.slots == ()
    assert legacy_spot.effective_slots() == (legacy_spot.tile,)
    legacy_route = grid_route(legacy_manifest, (legacy_spot.tile.x, legacy_spot.tile.y), "cafeteria-table-1")
    assert legacy_route is not None and legacy_route[0]["path"][-1] == legacy_manifest.spot("cafeteria-table-1").position.model_dump()


def _run_view(state: ReplayWorldState, sampled_at):
    header = ReplayRunHeader(
        run_id=state.run_id, experiment_id="exp-stage6", name="Stage 6",
        status=state.status.value, sim_time_ms=state.sim_time_ms, last_seq=state.last_seq,
        run_epoch=state.run_epoch, config_snapshot=state.config_snapshot,
        max_model_requests=1200, model_requests_used=0, model_requests_reserved=0,
        recovery_reason=None, created_at=sampled_at, updated_at=sampled_at,
    )
    return project_state_to_run_view(
        header, state, target_sim_time_ms=state.sim_time_ms, sampled_at=sampled_at,
    )


def test_repeat_and_zero_distance_redirect_match_snapshot_and_full_event_fold():
    world, config = _make_world("tsinghua17_hybrid", legacy=True)
    agent = world.agents["chen-yu"]
    folded = ReplayWorldState.from_config_snapshot(world.run_id, config)

    def apply(command, handler):
        world.set_execution_context(ExecutionContext(command.command_id, "corr-redirect"))
        events = _drafts_to_events(world, handler(command), start_seq=world.last_seq)
        for event in events:
            folded.apply_event(event)
        snapshot = ReplayWorldState.from_memento(world.create_memento(), config)
        now = events[-1].occurred_at
        assert _run_view(folded, now) == _run_view(snapshot, now)
        return events

    def move(target):
        return apply(ProposeActionCommand(
            command_id=f"move-{world.last_seq}", run_id=world.run_id,
            run_epoch=world.run_epoch, agent_plan_version=agent.plan_version,
            expires_at_sim_time_ms=world.sim_time_ms + 10000,
            resource_revisions=((target, world.locations[target].resource_version),),
            proposal=ActionProposal(agent_id=agent.agent_id, action=ActionType.MOVE,
                                    target=target, source="model", summary="前往目的地"),
        ), world.propose_action)

    apply(ValidateConfigCommand(command_id="validate", run_id=world.run_id), world.validate_config)
    apply(StartRunCommand(command_id="start", run_id=world.run_id), world.start_run)
    move("zhaolan-hall-tea")
    original = deepcopy(agent.current_action())
    move("zhaolan-hall-tea")
    assert agent.current_action() == original
    assert agent.plan_version == 1
    assert world.advance_time(16520)
    for event in _drafts_to_events(world, world.consume_clock_events(), start_seq=world.last_seq):
        folded.apply_event(event)
    assert (agent.position["tile_x"], agent.position["tile_y"]) == (23, 29)
    events = move("lotus-stone-bridge")
    assert events[-1].type == EventType.AGENT_ARRIVED
    assert agent.location_id == "lotus-stone-bridge"
    assert agent.current_action() is None
    assert folded.agents["chen-yu"].position == agent.position


def test_deterministic_initial_staggering_and_stage5_replay_parity():
    world, config = _make_world("tsinghua17_hybrid", "run-stage6-replay")
    manifest = load_map_manifest("tsinghua-grid-v1")

    # Verify deterministic staggered initial positions on Dorm 301/302/303
    expected_positions = assign_initial_agent_positions(manifest, config["agents"])
    dorm301_tiles = {
        (world.agents[aid].position["tile_x"], world.agents[aid].position["tile_y"])
        for aid in ("li-mu", "wang-yue", "zhao-hang", "xu-an")
    }
    dorm302_tiles = {
        (world.agents[aid].position["tile_x"], world.agents[aid].position["tile_y"])
        for aid in ("su-qing", "gu-ze", "he-ran", "shen-yi")
    }
    dorm303_tiles = {
        (world.agents[aid].position["tile_x"], world.agents[aid].position["tile_y"])
        for aid in ("bai-lu", "song-qi", "tang-mo")
    }
    assert len(dorm301_tiles) == 4
    assert len(dorm302_tiles) == 4
    assert dorm303_tiles == {(74, 4), (76, 4), (80, 4)}
    assert (80, 7) not in dorm303_tiles  # reserved Stage 9 cyan bed stays visibly empty!
    for aid, pos in expected_positions.items():
        assert world.agents[aid].position == pos

    # Execute multi-agent MOVEs + unrestricted WAIT location_notes + snapshot + StopRun
    all_events: list[DomainEvent] = []

    def apply(drafts):
        evs = _drafts_to_events(world, drafts, start_seq=world.last_seq)
        all_events.extend(evs)
        return evs

    world.set_execution_context(ExecutionContext("cmd-v", "corr-v"))
    apply(world.validate_config(ValidateConfigCommand(command_id="cmd-v", run_id=world.run_id)))
    world.set_execution_context(ExecutionContext("cmd-s", "corr-s"))
    apply(world.start_run(StartRunCommand(command_id="cmd-s", run_id=world.run_id)))

    # Two undergrads move to canteen-dining-tables (should receive two distinct chair slots)
    canteen_rev = ("canteen-dining-tables", world.locations["canteen-dining-tables"].resource_version)
    for aid in ("li-mu", "song-qi"):
        cid = f"cmd-move-{aid}"
        world.set_execution_context(ExecutionContext(cid, cid))
        apply(world.propose_action(ProposeActionCommand(
            command_id=cid,
            run_id=world.run_id,
            run_epoch=world.run_epoch,
            agent_plan_version=world.agents[aid].plan_version,
            expires_at_sim_time_ms=10000,
            resource_revisions=(canteen_rev,),
            proposal=ActionProposal(
                agent_id=aid,
                action=ActionType.MOVE,
                target="canteen-dining-tables",
                source="model",
                summary="去紫荆食堂吃饭",
            ),
        )))

    # Unrestricted dynamic notes on two different spots (study & office — no whitelist)
    for aid, note_text in (
        ("shen-zhixing", "书案上放着二校门测绘图纸"),
        ("zhou-ning", "303 宿舍预留空床已整理完毕"),
    ):
        cid = f"cmd-note-{aid}"
        world.set_execution_context(ExecutionContext(cid, cid))
        apply(world.propose_action(ProposeActionCommand(
            command_id=cid,
            run_id=world.run_id,
            run_epoch=world.run_epoch,
            agent_plan_version=world.agents[aid].plan_version,
            expires_at_sim_time_ms=10000,
            resource_revisions=(),
            proposal=ActionProposal(
                agent_id=aid,
                action=ActionType.WAIT,
                target=None,
                source="model",
                summary="留便签",
                activity_description="整理资料并留便签",
                duration_ms=5000,
                location_note=note_text,
            ),
        )))

    # Capture mid-run snapshot memento
    mid_memento = world.create_memento()
    mid_seq = world.last_seq

    # Advance time to complete li-mu's and song-qi's moves
    max_end = max(
        world.agents["li-mu"].action_ends_at_ms or 0,
        world.agents["song-qi"].action_ends_at_ms or 0,
    )
    world.sim_time_ms = max_end + 100
    for aid in ("li-mu", "song-qi"):
        ag = world.agents[aid]
        cid = f"cmd-comp-{aid}"
        world.set_execution_context(ExecutionContext(cid, cid))
        apply(world.complete_action(CompleteActionCommand(
            command_id=cid,
            run_id=world.run_id,
            run_epoch=world.run_epoch,
            agent_id=aid,
            action_id=ag.action_id,
            agent_plan_version=ag.plan_version,
            due_sim_time_ms=ag.action_ends_at_ms,
        )))

    assert world.agents["li-mu"].position != world.agents["song-qi"].position

    world.set_execution_context(ExecutionContext("cmd-stop", "corr-stop"))
    apply(world.stop_run(StopRunCommand(command_id="cmd-stop", run_id=world.run_id)))

    # Replay WITHOUT snapshot (full fold from config_snapshot)
    no_snap = ReplayWorldState.from_config_snapshot(world.run_id, config)
    for ev in all_events:
        DEFAULT_REPLAY_PROJECTOR.apply(no_snap, ev)

    # Replay WITH mid-run snapshot
    with_snap = ReplayWorldState.from_memento(mid_memento, config)
    for ev in all_events:
        if ev.seq > mid_seq:
            DEFAULT_REPLAY_PROJECTOR.apply(with_snap, ev)

    sampled_at = all_events[-1].occurred_at
    live = ReplayWorldState.from_memento(world.create_memento(), config)
    assert _run_view(no_snap, sampled_at) == _run_view(with_snap, sampled_at) == _run_view(live, sampled_at)
    for aid in sorted(world.agents):
        assert no_snap.agents[aid].position == world.agents[aid].position
        assert with_snap.agents[aid].position == world.agents[aid].position
        assert no_snap.agents[aid].location_id == world.agents[aid].location_id
        assert with_snap.agents[aid].location_id == world.agents[aid].location_id
    for lid in sorted(world.locations):
        assert no_snap.locations[lid].state.get("notes") == world.locations[lid].state.get("notes")
        assert with_snap.locations[lid].state.get("notes") == world.locations[lid].state.get("notes")


def test_readonly_info_text_prompt_ordering_and_full_preset_budget():
    manifest = load_map_manifest("tsinghua-grid-v1")
    known_locations = tuple(
        KnownLocation(
            location_id=spot.location_id,
            name=spot.name,
            position={"x": spot.position.x, "y": spot.position.y},
            is_open=True,
            arena_id=spot.arena_id,
        )
        for spot in manifest.spots
    )
    arena_info = tuple(
        f"[{spot.name}] {spot.info_text}"
        for spot in manifest.spots
        if spot.arena_id == "xuetang-classroom" and spot.info_text
    )
    assert len(arena_info) == 2

    cfg = default_v3_config("tsinghua17_hybrid")
    start = manifest.spot("xuetang-desks").tile
    route = grid_route(manifest, (start.x, start.y), "auditorium-seats")
    assert route
    # Include all 54 destinations while moving and the full retrieval Top-K.
    ctx = DecisionContext(
        run_id="run-prompt-test",
        agent_id="shen-zhixing",
        agent_name="沈知行",
        biography="清华建筑与人文学院教授，长期研究清华大学早期建筑与园林美学，温和博学且乐于启发后辈。",
        interests=("建筑史", "清华园林", "古典文献", "跨学科对话"),
        goals=("前往清华学堂与大礼堂准备跨学科讲座，并与陆明远教授及建筑系学生交流二校门与老馆空间历史",),
        relationships={"陆明远": "照澜园近邻与跨学科合作教授", "孙可": "建筑系博士生", "林夏": "人文系硕士生"},
        run_epoch=1,
        agent_plan_version=3,
        visible_facts=(),
        model_allowed=True,
        sim_time_ms=120000,
        location_id="xuetang-desks",
        location_name="清华学堂课桌区",
        arena_id="xuetang-classroom",
        arena_name="清华学堂教室",
        current_action=CurrentMoveAction(
            action_id="move-test", from_location_id="xuetang-desks", to_location_id="auditorium-seats",
            segments=route, started_at_ms=119900,
            ends_at_ms=119900 + sum(segment["duration_ms"] for segment in route),
        ),
        known_locations=known_locations,
        schedule=tuple(
            RuleScheduleItem(
                schedule_id=f"sched-{i}",
                at_sim_time_ms=150000 + i * 30000,
                target_location_id=manifest.spots[i].location_id,
                description=("教学研讨与文献查阅交流" * 8)[:80],
                priority="high" if i == 0 else "normal",
            )
            for i in range(8)
        ),
        nearby_agents=tuple(
            NearbyAgentView(
                agent_id=f"peer-{i}",
                name=f"同学{i}",
                status="waiting",
                activity_description="整理建筑笔记" * 20,
                distance_tiles=2.5 + i * 0.4,
            )
            for i in range(6)
        ),
        arena_environment_info=arena_info,
        nearby_notes=tuple(f"[清华学堂课桌区] {i}" + "讲座改期通知" * 19 + "请查看详情" for i in range(6)),
        known_activities=tuple(
            KnownActivityView(
                activity_id=f"act-{i}",
                name=f"清华校园主题活动{i}",
                location_id=manifest.spots[i].location_id,
                location_name=manifest.spots[i].name,
                arena_id=manifest.spots[i].arena_id,
                starts_at_ms=60000,
                ends_at_ms=360000,
            )
            for i in range(4)
        ),
        retrieved_memories=tuple(
            MemoryRefView(
                memory_id=f"mem-{i:032}",
                sim_time_ms=10000 + i * 5000,
                content=f"{i:02d}" + ("讲座后讨论建筑与人工智能课题" * 10)[:118],
                importance=8,
                is_new=(i == 0),
            )
            for i in range(12)
        ),
        trigger_summary="前往礼堂途中，收到活动改期通知",
        simulation_mode="hybrid",
        max_input_tokens_per_call=cfg["budget"]["max_input_tokens_per_call"],
        max_output_tokens_per_call=450,
    )

    _, user_prompt = build_decision_prompts(ctx)
    assert not user_prompt.endswith("..."), f"Decision prompt unexpectedly truncated (len={len(user_prompt)})"
    assert "【当前区域环境概况（只读）】" in user_prompt
    assert "【当前区域公开环境便签】" in user_prompt
    assert user_prompt.index("【当前区域环境概况（只读）】") < user_prompt.index("【当前区域公开环境便签】")
    assert user_prompt.index("【我的后续日程") < user_prompt.index("【相关记忆（Top-K）】")
    assert user_prompt.index("【相关记忆（Top-K）】") < user_prompt.index("【可前往地点】")
    assert all(memory.content in user_prompt for memory in ctx.retrieved_memories)
    destinations = user_prompt.split("【可前往地点】")[1]
    assert all(f"{spot.location_id}({spot.name})" in destinations for spot in manifest.spots)
    # Lower manually configured budgets must still be respected.
    manual = ctx.model_copy(update={"max_input_tokens_per_call": 3000})
    system, limited = build_decision_prompts(manual)
    assert len(system + limited) <= 5100

    _, plan_prompt = build_plan_prompts(ctx)
    assert not plan_prompt.endswith("..."), f"Plan prompt unexpectedly truncated (len={len(plan_prompt)})"
    assert plan_prompt.index("【近期关键记忆】") < plan_prompt.index("【可前往地点】")
    assert all(memory.content in plan_prompt for memory in ctx.retrieved_memories[:6])
    assert all(spot.location_id in plan_prompt.split("【可前往地点】")[1] for spot in manifest.spots)


def test_stage6_architecture_redlines():
    # Domain purity
    forbidden = {"sqlalchemy", "fastapi", "redis", "asyncpg", "openai", "anthropic"}
    domain_dir = Path(__file__).resolve().parents[1] / "app" / "domain"
    for path in domain_dir.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported = [name.name for name in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported = [node.module or ""]
            else:
                continue
            assert all(name.split(".")[0] not in forbidden for name in imported), path.name
            assert all(not name.startswith("app.infrastructure") for name in imported), path.name

    # Both published 0006 revisions share 0005 and converge at a single head.
    migrations_dir = Path(__file__).resolve().parents[1] / "alembic" / "versions"
    migration_files = sorted(p.name for p in migrations_dir.glob("*.py") if not p.name.startswith("__"))
    assert len(migration_files) == 8
    assert migration_files[-4:] == [
        "0005_memory_embeddings.py", "0006_cognitive_memory.py",
        "0006_world_objects.py", "0007_world_objects.py",
    ]

    # Zero new EventType / CommandKind enums
    assert tuple(e.value for e in EventType) == EVENT_TYPES
    assert tuple(c.value for c in CommandKind) == COMMAND_TYPES
