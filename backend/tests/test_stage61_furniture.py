"""Stage 6.1 slot geometry and domain routing, independent of licensed assets."""
from collections import Counter
from itertools import pairwise

import pytest
from pydantic import ValidationError

from app.domain.commands import CompleteActionCommand, ProposeActionCommand, StartRunCommand, ValidateConfigCommand
from app.domain.decisions import ActionProposal, ActionType
from app.domain.maps import GridMapManifest, MapSlot, get_map_public_view, load_map_manifest
from app.domain.movement import action_position, grid_astar, grid_route, redirect_grid_route
from app.domain.world import ExecutionContext
from test_stage6_tsinghua_map import _drafts_to_events, _make_world


MAP = load_map_manifest("tsinghua-grid-v1")


def test_furniture_endpoint_contract():
    view = get_map_public_view(MAP.map_id)
    slots = [slot for spot in view.spots for slot in spot.slots]
    assert Counter(s.kind for s in slots) == {
        "bed": 18, "chair": 76, "bench": 12, "auditorium_seat": 12,
        "sofa": 11, "standing": 90, "free": 40,
    }
    assert MAP.furniture_tiles == {(s.x, s.y) for s in slots if s.facing}
    assert not MapSlot(x=1, y=1).endpoint_only
    assert "furniture_tiles" not in view.model_dump()
    directions = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
    for s in slots:
        if s.kind == "chair":
            dx, dy = directions[s.facing]
            assert MAP.collision_grid[s.y + dy][s.x + dx], (s, "no desk in front")
    for x, y in [(69, 21), (73, 32), (71, 44)]:
        assert not MAP.is_walkable(x, y)
    assert MAP.is_walkable(69, 22)
    assert all(s.facing == "up" for s in MAP.spot("auditorium-seats").slots)
    assert [(s.x, s.y, s.facing) for s in MAP.spot("dorm-301-desk").slots] == [
        (59, 4, "down"), (60, 4, "down"), (59, 6, "up"), (60, 6, "up"),
    ]
    for s in slots:
        path = grid_astar(MAP, (41, 30), (s.x, s.y))
        assert path and path[-1] == (s.x, s.y)
        assert MAP.furniture_tiles.isdisjoint(path[1:-1])
    # The middle seat cannot be accessed horizontally through either neighbour.
    data = MAP.model_dump(mode="json")
    for y in (13, 15):
        data["collision_grid"][y][38] = 1
    with pytest.raises(ValidationError, match="Unreachable"):
        GridMapManifest.model_validate(data)


@pytest.mark.parametrize("target,capacity", [
    ("dorm-301-desk", 4), ("auditorium-seats", 12), ("canteen-dining-tables", 12),
])
def test_fill_then_overflow_and_settle(target, capacity):
    world, _ = _make_world("tsinghua17_hybrid")
    world.set_execution_context(ExecutionContext("start", "test"))

    def submit(drafts):
        _drafts_to_events(world, drafts, start_seq=world.last_seq)

    submit(world.validate_config(ValidateConfigCommand(command_id="validate", run_id=world.run_id)))
    submit(world.start_run(StartRunCommand(command_id="start", run_id=world.run_id)))
    seats = {(s.x, s.y) for s in MAP.spot(target).slots}
    agents = list(world.agents.values())[:capacity + 1]
    if target == "dorm-301-desk":
        agents = [world.agents[k] for k in ("li-mu", "wang-yue", "zhao-hang", "xu-an", "tang-mo")]
    chosen = []
    for agent in agents:
        cid = "go-" + agent.agent_id
        world.set_execution_context(ExecutionContext(cid, "test"))
        submit(world.propose_action(ProposeActionCommand(
            command_id=cid, run_id=world.run_id, run_epoch=world.run_epoch,
            agent_plan_version=agent.plan_version, expires_at_sim_time_ms=10000,
            resource_revisions=((target, world.locations[target].resource_version),),
            proposal=ActionProposal(agent_id=agent.agent_id, action=ActionType.MOVE,
                                    target=target, source="model", summary="前往座位"),
        )))
        end = agent.action_payload["segments"][-1]["path"][-1]
        chosen.append(MAP.pixel_to_tile(end["x"], end["y"]))
    assert set(chosen[:-1]) == seats and chosen[-1] in seats
    world.advance_time(max(a.action_ends_at_ms for a in agents))
    for agent, tile in zip(agents, chosen, strict=True):
        cid = "arrive-" + agent.agent_id
        world.set_execution_context(ExecutionContext(cid, "test"))
        submit(world.complete_action(CompleteActionCommand(
            command_id=cid, run_id=world.run_id, run_epoch=world.run_epoch,
            agent_id=agent.agent_id, action_id=agent.action_id,
            agent_plan_version=agent.plan_version, due_sim_time_ms=agent.action_ends_at_ms,
        )))
        assert agent.location_id == target
        assert (agent.position["tile_x"], agent.position["tile_y"]) == tile


def test_tang_mo_leaves_bed_without_crossing_song_qi():
    world, _ = _make_world("tsinghua17_hybrid")
    tang = world.agents["tang-mo"].position
    song = world.agents["song-qi"].position
    for slot in MAP.spot("dorm-303-desk").slots:
        path = grid_astar(MAP, (tang["tile_x"], tang["tile_y"]), (slot.x, slot.y))
        assert path and (song["tile_x"], song["tile_y"]) not in path
        assert MAP.furniture_tiles.isdisjoint(path[1:-1])


@pytest.mark.parametrize("start,end,fraction,first", [
    ((38, 13), (38, 14), .75, (38, 13)),  # entering
    ((38, 14), (38, 13), .25, (38, 13)),  # leaving
    ((37, 14), (38, 14), .75, (37, 14)),  # adjacent seats
    ((38, 13), (38, 14), 1, (38, 16)),  # due, not settled
    ((38, 13), (38, 14), 1.1, (38, 16)),
])
def test_redirect_at_furniture_edge(start, end, fraction, first):
    loc = "auditorium-seats"
    action = dict(started_at_ms=0, ends_at_ms=MAP.ms_per_tile,
                  segments=grid_route(MAP, start, loc, target_tile=end))
    now = round(MAP.ms_per_tile * fraction)
    route = redirect_grid_route(MAP, action, now, loc, target_tile=(38, 16))
    path = route[0]["path"]
    assert path[0] == action_position(action, now)
    assert path[1] == MAP.tile_center(*first)
    assert path[-1] == MAP.tile_center(38, 16)
    for a, b in pairwise(path):
        assert (a["x"] == b["x"]) != (a["y"] == b["y"])
