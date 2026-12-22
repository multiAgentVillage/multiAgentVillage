"""Deterministic route selection, 4-neighbor orthogonal A*, and position sampling."""
from __future__ import annotations

from collections import deque
from heapq import heappop, heappush
from math import hypot
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.domain.maps import GridMapManifest

_ORTHOGONAL_DIRS: tuple[tuple[int, int], ...] = ((0, -1), (0, 1), (-1, 0), (1, 0))


def shortest_route(routes: list[dict], source: str, target: str) -> list[dict] | None:
    """Dijkstra with route-ID-sequence tie breaking, independent of input order."""
    adjacency: dict[str, list[tuple[str, dict]]] = {}
    for route in routes:
        segment = {"route_id": route["route_id"], "path": route["path"],
                   "duration_ms": route["duration_ms"]}
        adjacency.setdefault(route["from_location_id"], []).append((route["to_location_id"], segment))
        if route["bidirectional"]:
            reverse = {**segment, "path": list(reversed(segment["path"]))}
            adjacency.setdefault(route["to_location_id"], []).append((route["from_location_id"], reverse))
    pending = [(0, (), source)]
    best: dict[str, tuple[int, tuple[str, ...]]] = {source: (0, ())}
    paths: dict[str, list[dict]] = {source: []}
    while pending:
        duration, route_ids, location = heappop(pending)
        if best[location] != (duration, route_ids):
            continue
        if location == target:
            return paths[location]
        for following, segment in adjacency.get(location, []):
            candidate = (duration + segment["duration_ms"], (*route_ids, segment["route_id"]))
            if following not in best or candidate < best[following]:
                best[following] = candidate
                paths[following] = [*paths[location], segment]
                heappush(pending, (*candidate, following))
    return None


def interpolate_path(path: list[dict], fraction: float) -> dict:
    if not path:
        raise ValueError("A route path cannot be empty")
    fraction = max(0.0, min(1.0, fraction))
    lengths = [hypot(b["x"] - a["x"], b["y"] - a["y"]) for a, b in zip(path, path[1:])]
    remaining = sum(lengths) * fraction
    for index, length in enumerate(lengths):
        if remaining <= length and length > 0:
            a, b = path[index:index + 2]
            ratio = remaining / length
            return {"x": a["x"] + (b["x"] - a["x"]) * ratio,
                    "y": a["y"] + (b["y"] - a["y"]) * ratio}
        remaining -= length
    return dict(path[-1])


def action_position(action: dict, sim_time_ms: int) -> dict:
    elapsed = max(0, sim_time_ms - action["started_at_ms"])
    segments = action["segments"]
    for segment in segments:
        if elapsed <= segment["duration_ms"]:
            return interpolate_path(segment["path"], elapsed / segment["duration_ms"])
        elapsed -= segment["duration_ms"]
    return dict(segments[-1]["path"][-1])


def _length(path: list[dict]) -> float:
    return sum(hypot(b["x"] - a["x"], b["y"] - a["y"]) for a, b in zip(path, path[1:]))


def _path_from(path: list[dict], distance: float, position: dict) -> list[dict]:
    """Keep the vertices beyond the turn point and start at the exact old pose."""
    if distance <= 0:
        return [position, *path[1:]]
    for index, (a, b) in enumerate(zip(path, path[1:])):
        length = hypot(b["x"] - a["x"], b["y"] - a["y"])
        if distance < length:
            return [position, *path[index + 1:]]
        distance -= length
    return [position]


def redirect_route(routes: list[dict], action: dict, sim_time_ms: int, target: str) -> list[dict] | None:
    """Find the shortest legal continuation from an in-flight route position."""
    if sim_time_ms >= action["ends_at_ms"]:
        return shortest_route(routes, action["to_location_id"], target)

    elapsed = max(0, sim_time_ms - action["started_at_ms"])
    for segment in action["segments"]:
        duration = segment["duration_ms"]
        if elapsed < duration:
            break
        elapsed -= duration
    route = next((route for route in routes if route["route_id"] == segment["route_id"]), None)
    if route is None:
        return None

    # A previously redirected segment is already clipped. Its final vertex
    # identifies its direction on the original edge, even on a second redirect.
    forward_path = route["path"]
    source, destination = route["from_location_id"], route["to_location_id"]
    if segment["path"][-1] != forward_path[-1]:
        forward_path = list(reversed(forward_path))
        source, destination = destination, source
    length = _length(forward_path)
    fraction = elapsed / duration
    position = interpolate_path(segment["path"], fraction)
    remaining = _length(segment["path"]) * (1 - fraction)
    travelled = max(0, length - remaining)
    candidates = [(destination, forward_path, travelled, remaining)]
    if route["bidirectional"]:
        candidates.append((source, list(reversed(forward_path)), remaining, travelled))

    paths = []
    for endpoint, path, offset, distance in candidates:
        tail = shortest_route(routes, endpoint, target)
        if tail is None:
            continue
        if distance > 1e-8:
            tail = [{
                "route_id": route["route_id"], "path": _path_from(path, offset, position),
                "duration_ms": max(1, round(route["duration_ms"] * distance / length)),
            }, *tail]
        paths.append(tail)
    return min(paths, key=lambda path: (
        sum(segment["duration_ms"] for segment in path),
        tuple(segment["route_id"] for segment in path),
    ), default=None)


def grid_astar(
    manifest: GridMapManifest,
    start: tuple[int, int],
    goal: tuple[int, int],
) -> list[tuple[int, int]] | None:
    """Deterministic 4-neighbor orthogonal A* with heap key (f, g, y, x)."""
    sx, sy = start
    gx, gy = goal
    if not manifest.is_walkable(sx, sy) or not manifest.is_walkable(gx, gy):
        return None
    if start == goal:
        return [start]

    h0 = abs(sx - gx) + abs(sy - gy)
    open_heap: list[tuple[int, int, int, int]] = [(h0, 0, sy, sx)]
    best_g: dict[tuple[int, int], int] = {start: 0}
    came_from: dict[tuple[int, int], tuple[int, int]] = {}
    furniture = manifest.furniture_tiles

    while open_heap:
        _, g_score, y, x = heappop(open_heap)
        current = (x, y)
        if best_g.get(current) != g_score:
            continue
        if current == goal:
            path = [current]
            while current in came_from:
                current = came_from[current]
                path.append(current)
            path.reverse()
            return path
        next_g = g_score + 1
        for dx, dy in _ORTHOGONAL_DIRS:
            nx, ny = x + dx, y + dy
            if not manifest.is_walkable(nx, ny):
                continue
            neighbor = (nx, ny)
            if neighbor != goal and neighbor in furniture:
                continue
            prev_g = best_g.get(neighbor)
            if prev_g is None or next_g < prev_g:
                best_g[neighbor] = next_g
                came_from[neighbor] = current
                f_score = next_g + abs(nx - gx) + abs(ny - gy)
                heappush(open_heap, (f_score, next_g, ny, nx))
    return None


def compress_tile_path(manifest: GridMapManifest, tiles: list[tuple[int, int]]) -> list[dict[str, float]]:
    """Collapse collinear tile steps into start, corner turns, and goal pixel centers."""
    if not tiles:
        return []
    if len(tiles) == 1:
        return [manifest.tile_center(*tiles[0])]
    kept: list[tuple[int, int]] = [tiles[0]]
    for index in range(1, len(tiles) - 1):
        prev_x, prev_y = tiles[index - 1]
        curr_x, curr_y = tiles[index]
        next_x, next_y = tiles[index + 1]
        if (curr_x - prev_x, curr_y - prev_y) != (next_x - curr_x, next_y - curr_y):
            kept.append((curr_x, curr_y))
    kept.append(tiles[-1])
    return [manifest.tile_center(tx, ty) for tx, ty in kept]


def grid_route(
    manifest: GridMapManifest,
    start_tile: tuple[int, int],
    target_location_id: str | None,
    *,
    target_tile: tuple[int, int] | None = None,
) -> list[dict] | None:
    """Compute a single compressed ActionSegment via deterministic orthogonal A*."""
    spot = manifest.spot(target_location_id) if target_location_id else None
    if spot is None and (target_location_id is not None or target_tile is None):
        return None
    goal = target_tile if target_tile is not None else (spot.tile.x, spot.tile.y)
    tiles = grid_astar(manifest, start_tile, goal)
    if tiles is None:
        return None
    steps = len(tiles) - 1
    if steps == 0:
        return []
    return [{
        "route_id": f"grid:{manifest.map_id}",
        "path": compress_tile_path(manifest, tiles),
        "duration_ms": max(1, steps * manifest.ms_per_tile),
    }]


def nearest_walkable_tile(manifest: GridMapManifest, x: float, y: float) -> tuple[int, int]:
    """Snap a pixel coordinate to its walkable tile, or closest walkable tile deterministically."""
    tx, ty = manifest.pixel_to_tile(x, y)
    if manifest.is_walkable(tx, ty):
        return (tx, ty)
    visited = {(tx, ty)}
    queue = deque([(tx, ty)])
    candidates: list[tuple[float, int, int]] = []
    while queue and not candidates:
        for _ in range(len(queue)):
            cx, cy = queue.popleft()
            for dx, dy in _ORTHOGONAL_DIRS:
                nx, ny = cx + dx, cy + dy
                if not manifest.in_bounds(nx, ny) or (nx, ny) in visited:
                    continue
                visited.add((nx, ny))
                if manifest.is_walkable(nx, ny):
                    center = manifest.tile_center(nx, ny)
                    candidates.append((hypot(center["x"] - x, center["y"] - y), ny, nx))
                else:
                    queue.append((nx, ny))
    if not candidates:
        raise ValueError(f"Map {manifest.map_id} has no walkable tiles")
    _, best_y, best_x = min(candidates)
    return (best_x, best_y)


def _point_on_orthogonal_segment(point: dict[str, float], a: dict[str, float], b: dict[str, float]) -> bool:
    eps = 1e-6
    if abs(a["x"] - b["x"]) <= eps and abs(point["x"] - a["x"]) <= eps:
        return min(a["y"], b["y"]) - eps <= point["y"] <= max(a["y"], b["y"]) + eps
    if abs(a["y"] - b["y"]) <= eps and abs(point["y"] - a["y"]) <= eps:
        return min(a["x"], b["x"]) - eps <= point["x"] <= max(a["x"], b["x"]) + eps
    return False


def redirect_grid_route(
    manifest: GridMapManifest,
    action: dict,
    sim_time_ms: int,
    target_location_id: str | None,
    *,
    target_tile: tuple[int, int] | None = None,
) -> list[dict] | None:
    """Reroute from an in-flight position without visual jumps or corner clipping."""
    spot = manifest.spot(target_location_id) if target_location_id else None
    if spot is None and (target_location_id is not None or target_tile is None):
        return None
    if sim_time_ms >= action["ends_at_ms"]:
        segments = action.get("segments") or []
        if segments and segments[-1].get("path"):
            end_pos = segments[-1]["path"][-1]
            end_tile = nearest_walkable_tile(manifest, float(end_pos["x"]), float(end_pos["y"]))
            return grid_route(manifest, end_tile, target_location_id, target_tile=target_tile)
        end_spot = manifest.spot(action["to_location_id"])
        if end_spot is None:
            return None
        return grid_route(manifest, (end_spot.tile.x, end_spot.tile.y), target_location_id, target_tile=target_tile)

    raw_pos = action_position(action, sim_time_ms)
    turn_pos = {"x": float(raw_pos["x"]), "y": float(raw_pos["y"])}
    snap_tile = nearest_walkable_tile(manifest, turn_pos["x"], turn_pos["y"])
    goal_tile = target_tile if target_tile is not None else (spot.tile.x, spot.tile.y)
    if snap_tile in manifest.furniture_tiles and snap_tile != goal_tile:
        # Between an aisle and a seat, exit on that same edge. Routing from
        # the seat centre could cut through its opposite side on a redirect.
        center = manifest.tile_center(*snap_tile)
        dx, dy = turn_pos["x"] - center["x"], turn_pos["y"] - center["y"]
        if abs(dx) > 1e-6 or abs(dy) > 1e-6:
            offset = (1 if dx > 0 else -1, 0) if abs(dx) > abs(dy) else (0, 1 if dy > 0 else -1)
            edge = (snap_tile[0] + offset[0], snap_tile[1] + offset[1])
            end = action["segments"][-1]["path"][-1]
            entering = snap_tile == manifest.pixel_to_tile(end["x"], end["y"])
            # Even on a direct hop between adjacent seats, return towards
            # the departure side rather than completing a cancelled arrival.
            if manifest.is_walkable(*edge) and (entering or edge not in manifest.furniture_tiles):
                snap_tile = edge
    tiles = grid_astar(manifest, snap_tile, goal_tile)
    if tiles is None:
        return None

    target_center = manifest.tile_center(*goal_tile)
    if len(tiles) == 1:
        dist = hypot(target_center["x"] - turn_pos["x"], target_center["y"] - turn_pos["y"])
        if dist <= 1e-6:
            return []
        return [{
            "route_id": f"grid:{manifest.map_id}",
            "path": [turn_pos, target_center],
            "duration_ms": max(1, round(dist / manifest.tile_size_px * manifest.ms_per_tile)),
        }]

    waypoints = compress_tile_path(manifest, tiles)
    snap_center = waypoints[0]
    next_vertex = waypoints[1]
    if hypot(turn_pos["x"] - snap_center["x"], turn_pos["y"] - snap_center["y"]) <= 1e-6:
        path = waypoints
    elif _point_on_orthogonal_segment(turn_pos, snap_center, next_vertex):
        # Already between snap_center and next_vertex along the exact orthogonal axis.
        path = [turn_pos, *waypoints[1:]]
    else:
        # Turn cleanly at snap_center (inside the walkable tile) to guarantee zero corner clipping.
        path = [turn_pos, *waypoints]

    total_px = _length(path)
    duration_ms = max(1, round(total_px / manifest.tile_size_px * manifest.ms_per_tile))
    return [{
        "route_id": f"grid:{manifest.map_id}",
        "path": path,
        "duration_ms": duration_ms,
    }]
