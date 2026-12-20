"""Pure validation and change planning. Only CampusWorld commits changes."""
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from app.domain.errors import CommandRejected
from app.domain.events import EventType

from .events import Change
from .models import WorldObject
from .settings import ObjectSettings
from .visibility import Tile, reachable, visible


class Grid(Protocol):
    @property
    def map_id(self) -> str: ...
    def is_walkable(self, tile_x: int, tile_y: int) -> bool: ...
    def arena_at(self, tile_x: int, tile_y: int) -> str | None: ...


@dataclass(frozen=True)
class Actor:
    """Built from authoritative state, never from a client-supplied position."""
    agent_id: str
    tile: Tile | None
    awake: bool
    idle: bool
    automated: bool = True


@dataclass(frozen=True)
class ObjectService:
    settings: ObjectSettings
    objects: Mapping[str, WorldObject]
    grid: Grid | None
    radius: int

    def _grid(self) -> Grid:
        if not self.settings.enabled or self.grid is None:
            raise CommandRejected("objects_disabled")
        return self.grid

    def _current(self, oid: str, version: int | None) -> WorldObject:
        obj = self.objects.get(oid)
        if not obj or version != obj.version:
            raise CommandRejected("stale_object")
        return obj

    def place_object(self, *, oid: str, tile: Tile, name: str, description: str,
                     portable: bool, visibility: Literal["public", "room"]) -> Change:
        grid = self._grid()
        if not self.settings.allow_user_placement:
            raise CommandRejected("placement_disabled")
        if (not name.strip() or len(name) > 40 or len(description) > 240
                or any(ord(c) < 32 for c in name + description)):
            raise CommandRejected("invalid_object_text")
        if oid in self.objects:
            raise CommandRejected("duplicate_object")
        if len(self.objects) >= self.settings.max_objects:
            raise CommandRejected("object_limit")
        if not grid.is_walkable(*tile):
            raise CommandRejected("invalid_object_tile")
        arena = grid.arena_at(*tile)
        if visibility == "room" and not arena:
            raise CommandRejected("missing_arena")
        return Change(EventType.OBJECT_PLACED, WorldObject(
            object_id=oid, map_id=grid.map_id, name=name.strip(), description=description.strip(),
            visibility=visibility, portable=portable, arena_id=arena, tile_x=tile[0], tile_y=tile[1],
        ))

    def remove_object(self, oid: str, version: int) -> Change:
        """Observer command only. No actor action dispatches to this method."""
        grid = self._grid()
        if not self.settings.allow_user_placement:
            raise CommandRejected("placement_disabled")
        obj = self._current(oid, version)
        if obj.holder_id:
            raise CommandRejected("object_held")
        if obj.map_id not in (None, grid.map_id):
            raise CommandRejected("wrong_map")
        return Change(EventType.OBJECT_REMOVED, obj)

    def interact(self, actor: Actor, *, action: str, oid: str, version: int | None,
                 hide: bool = False) -> Change:
        """The same two permitted actions serve AI and future server-authenticated players."""
        grid = self._grid()
        if actor.automated and not self.settings.enable_ai_reaction:
            raise CommandRejected("ai_reaction_disabled")
        if not actor.awake or not actor.idle:
            raise CommandRejected("actor_busy")
        if action not in ("PICK_UP", "PLACE") or (hide and action != "PLACE"):
            raise CommandRejected("invalid_action")
        obj = self._current(oid, version)
        if not actor.tile or not grid.is_walkable(*actor.tile):
            raise CommandRejected("invalid_object_tile")
        arena = grid.arena_at(*actor.tile)
        if action == "PICK_UP":
            if not self.settings.allow_agent_pickup:
                raise CommandRejected("pickup_disabled")
            if (obj.map_id not in (None, grid.map_id) or actor.agent_id not in obj.observed_by
                    or not visible(obj, arena, actor.tile, self.radius)
                    or not reachable(obj, arena, actor.tile)):
                raise CommandRejected("object_out_of_reach")
            moved = obj.moved(holder_id=actor.agent_id, tile_x=None, tile_y=None, arena_id=None, hidden=False)
        else:
            if obj.holder_id != actor.agent_id:
                raise CommandRejected("not_object_holder")
            if hide and not self.settings.allow_agent_hiding:
                raise CommandRejected("hiding_disabled")
            if obj.visibility == "room" and not arena:
                raise CommandRejected("missing_arena")
            moved = obj.moved(holder_id=None, map_id=grid.map_id, tile_x=actor.tile[0],
                              tile_y=actor.tile[1], arena_id=arena, hidden=hide)
        return Change(EventType.OBJECT_MOVED, moved, actor.agent_id, action)

    def observations(self, actors: Iterable[Actor]) -> Iterable[Change]:
        if not self.settings.enabled or not self.grid or not self.objects:
            return
        grid = self.grid
        ground = [o for _, o in sorted(self.objects.items())
                  if not o.holder_id and o.map_id in (None, grid.map_id)]
        if not ground:
            return
        for actor in actors:
            if not actor.awake or not actor.tile or (actor.automated and not self.settings.enable_ai_reaction):
                continue
            arena = grid.arena_at(*actor.tile)
            for obj in ground:
                if actor.agent_id not in obj.observed_by and visible(obj, arena, actor.tile, self.radius):
                    yield Change(EventType.OBJECT_OBSERVED, obj, actor.agent_id)
