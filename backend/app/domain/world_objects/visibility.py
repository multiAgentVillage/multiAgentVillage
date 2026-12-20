"""Shared spatial rules for perception, decisions and authoritative pickup."""
from .models import ObjectView, WorldObject

Tile = tuple[int, int]


def visible(obj: ObjectView, arena: str | None, tile: Tile | None, radius: int) -> bool:
    if obj.holder_id or not tile or obj.tile_x is None or obj.tile_y is None:
        return False
    distance = abs(obj.tile_x - tile[0]) + abs(obj.tile_y - tile[1])
    if obj.hidden:
        return arena == obj.arena_id and distance <= 1
    if obj.visibility == "room":
        return arena is not None and arena == obj.arena_id
    return distance <= radius


def reachable(obj: ObjectView, arena: str | None, tile: Tile | None) -> bool:
    # Agents navigate between spot slots. Room items are reachable from any slot in that room.
    return obj.portable and arena == obj.arena_id and visible(obj, arena, tile, 2)


def inventory(objects: dict[str, WorldObject], agent_id: str) -> tuple[ObjectView, ...]:
    return tuple(obj.view() for _, obj in sorted(objects.items()) if obj.holder_id == agent_id)


def perceived_objects(objects: dict[str, WorldObject], agent_id: str, arena: str | None,
                      tile: Tile | None, radius: int, *, map_id: str) -> tuple[ObjectView, ...]:
    return inventory(objects, agent_id) + tuple(
        obj.view() for _, obj in sorted(objects.items())
        if obj.map_id in (None, map_id) and agent_id in obj.observed_by and visible(obj, arena, tile, radius)
    )
