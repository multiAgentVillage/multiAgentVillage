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
