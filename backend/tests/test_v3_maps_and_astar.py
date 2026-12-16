"""Static campus-grid-v1 invariants, Tiled sync, and deterministic orthogonal A* tests."""
import json
from pathlib import Path

import pytest

from app.maps.maps import MapNotFoundError, get_map_public_view, list_maps, load_map_manifest
from app.simulation.movement import (
    action_position, compress_tile_path, grid_astar, grid_route,
    nearest_walkable_tile, redirect_grid_route,
)


def test_campus_grid_v1_manifest_invariants_and_tiled_json_sync():
    summaries = list_maps()
    assert any(item.map_id == "campus-grid-v1" for item in summaries)

    manifest = load_map_manifest("campus-grid-v1")
    assert (manifest.width_tiles, manifest.height_tiles) == (60, 40)
    assert manifest.tile_size_px == 32
    assert manifest.ms_per_tile == 350
    assert manifest.tiled_map_url == "/maps/campus-grid-v1/tiled.json"
    assert len(manifest.sectors) == 6
    assert len(manifest.arenas) == 11
    assert len(manifest.spots) == 26
    assert manifest.spot("library-desk-1") is not None

    public_view = get_map_public_view("campus-grid-v1").model_dump(mode="json")
    assert "collision_grid" not in public_view
    assert "arena_grid" not in public_view
    assert len(public_view["spots"]) == 26

    with pytest.raises(MapNotFoundError):
        load_map_manifest("non-existent-map")

    # Verify frontend Tiled JSON matches manifest collision grid & spots 1:1
    tiled_path = Path(__file__).resolve().parents[2] / "frontend" / "public" / "maps" / "campus-grid-v1" / "tiled.json"
    tiled = json.loads(tiled_path.read_text(encoding="utf-8"))
    assert (tiled["width"], tiled["height"], tiled["tilewidth"], tiled["tileheight"]) == (60, 40, 32, 32)
    collision_layer = next(layer for layer in tiled["layers"] if layer["name"] == "collision")
    for y in range(40):
        for x in range(60):
            tiled_blocked = 1 if collision_layer["data"][y * 60 + x] != 0 else 0
            assert tiled_blocked == manifest.collision_grid[y][x]
    spots_layer = next(layer for layer in tiled["layers"] if layer["name"] == "spots")
    assert {obj["name"] for obj in spots_layer["objects"]} == {spot.location_id for spot in manifest.spots}


def test_all_spot_pairs_orthogonal_astar_connected_and_never_clips_walls():
    manifest = load_map_manifest("campus-grid-v1")
    spots = manifest.spots
    for origin in spots:
        for destination in spots:
            if origin.location_id == destination.location_id:
                continue
            start = (origin.tile.x, origin.tile.y)
            goal = (destination.tile.x, destination.tile.y)
            tiles = grid_astar(manifest, start, goal)
            assert tiles is not None, f"Unreachable pair {origin.location_id} -> {destination.location_id}"
            assert tiles[0] == start and tiles[-1] == goal
            for a, b in zip(tiles, tiles[1:]):
                assert abs(a[0] - b[0]) + abs(a[1] - b[1]) == 1
                assert manifest.is_walkable(*b)

            # Verify corner compression removes redundant collinear steps
            points = compress_tile_path(manifest, tiles)
            assert points[0] == manifest.tile_center(*start)
            assert points[-1] == manifest.tile_center(*goal)
            for p0, p1, p2 in zip(points, points[1:], points[2:]):
                same_x = abs(p0["x"] - p1["x"]) < 1e-6 and abs(p1["x"] - p2["x"]) < 1e-6
                same_y = abs(p0["y"] - p1["y"]) < 1e-6 and abs(p1["y"] - p2["y"]) < 1e-6
                assert not (same_x or same_y), "Compressed path still has collinear interior vertex"


def test_astar_is_deterministic_and_routes_around_room_walls():
    manifest = load_map_manifest("campus-grid-v1")
    desk = manifest.spot("library-desk-2")
    carrel = manifest.spot("library-carrel")
    assert desk is not None and carrel is not None

    # library-desk-2 (31,8) and library-carrel (37,8) are separated by solid wall at x=35 (door at y=9..10)
    tiles = grid_astar(manifest, (desk.tile.x, desk.tile.y), (carrel.tile.x, carrel.tile.y))
    assert tiles is not None
    assert (35, 8) not in tiles
    assert any(tile in ((35, 9), (35, 10)) for tile in tiles)

    # 20 repeated calls produce identical segments
    first = grid_route(manifest, (desk.tile.x, desk.tile.y), "cafeteria-table-1")
    assert first is not None and len(first) == 1
    assert first[0]["route_id"] == "grid:campus-grid-v1"
    for _ in range(20):
        assert grid_route(manifest, (desk.tile.x, desk.tile.y), "cafeteria-table-1") == first


def test_in_flight_grid_redirect_is_continuous_and_never_enters_blocked_tiles():
    manifest = load_map_manifest("campus-grid-v1")
    start_spot = manifest.spot("lecture-seats-front")
    assert start_spot is not None
    initial = grid_route(manifest, (start_spot.tile.x, start_spot.tile.y), "cafeteria-table-1")
    assert initial is not None
    action = {
        "action_id": "act-1",
        "type": "MOVE",
        "from_location_id": "lecture-seats-front",
        "to_location_id": "cafeteria-table-1",
        "segments": initial,
        "started_at_ms": 1000,
        "ends_at_ms": 1000 + initial[0]["duration_ms"],
    }

    # Mid-flight at 35% of journey, redirect to library-desk-1
    redirect_time = 1000 + int(initial[0]["duration_ms"] * 0.35)
    turn_pos = action_position(action, redirect_time)
    redirected = redirect_grid_route(manifest, action, redirect_time, "library-desk-1")
    assert redirected is not None and len(redirected) == 1
    seg = redirected[0]
    assert seg["path"][0] == pytest.approx(turn_pos)
    assert seg["path"][-1] == manifest.spot("library-desk-1").position.model_dump()

    # Sample 40 intermediate points along the redirected path: every point must fall on a walkable tile
    new_action = {
        "started_at_ms": redirect_time,
        "ends_at_ms": redirect_time + seg["duration_ms"],
        "segments": redirected,
    }
    for step in range(41):
        t = redirect_time + int(seg["duration_ms"] * step / 40)
        pos = action_position(new_action, t)
        tx, ty = manifest.pixel_to_tile(pos["x"], pos["y"])
        assert manifest.is_walkable(tx, ty), f"Redirected path crossed wall at tile ({tx}, {ty})"

    # Nearest walkable tile fallback snaps from blocked wall cell deterministically
    snap = nearest_walkable_tile(manifest, 0.0, 0.0)
    assert manifest.is_walkable(*snap)
