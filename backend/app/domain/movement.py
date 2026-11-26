"""Deterministic route selection and simulation-time position sampling."""
from heapq import heappop, heappush
from math import hypot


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
