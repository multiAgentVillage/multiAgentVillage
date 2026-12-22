"""Pure domain static grid map manifest contracts and cached loader.

Static map assets live outside runs.config_snapshot and RunView.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from functools import cached_property, lru_cache
import json
from math import floor
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, StrictBool, StrictInt, StrictStr, model_validator

from app.domain.contract_types import ContractModel, Identifier, NonNegativeInt, PositiveInt

BoundedId = Annotated[Identifier, Field(max_length=128)]
MapName = Annotated[StrictStr, Field(min_length=1, max_length=200)]


class MapNotFoundError(LookupError):
    """Raised when a referenced static map_id is not registered."""


class TileCoord(ContractModel):
    x: NonNegativeInt
    y: NonNegativeInt


class MapSlot(TileCoord):
    kind: Literal["bed", "chair", "auditorium_seat", "sofa", "bench", "standing", "free"] | None = None
    facing: Literal["up", "down", "left", "right"] | None = None

    @property
    def endpoint_only(self) -> bool:
        return self.kind not in (None, "standing", "free")


class PixelPoint(ContractModel):
    x: Annotated[float, Field(strict=True, allow_inf_nan=False)]
    y: Annotated[float, Field(strict=True, allow_inf_nan=False)]


class SectorSpec(ContractModel):
    sector_id: BoundedId
    name: MapName


class ArenaSpec(ContractModel):
    arena_id: BoundedId
    sector_id: BoundedId
    name: MapName
    indoor: StrictBool


class MapSpot(ContractModel):
    location_id: BoundedId
    name: MapName
    sector_id: BoundedId
    arena_id: BoundedId
    object_name: MapName
    tile: TileCoord
    position: PixelPoint
    capacity: NonNegativeInt | None = None
    default_tags: tuple[StrictStr, ...] = ()
    slots: tuple[MapSlot, ...] = ()
    info_text: Annotated[StrictStr, Field(min_length=1, max_length=200)] | None = None

    def effective_slots(self) -> tuple[TileCoord, ...]:
        return self.slots if self.slots else (self.tile,)


class MapSummary(ContractModel):
    map_id: BoundedId
    version: PositiveInt
    name: MapName
    width_tiles: PositiveInt
    height_tiles: PositiveInt
    tile_size_px: PositiveInt


class MapPublicView(ContractModel):
    """Lightweight public manifest without collision_grid / arena_grid matrices."""

    map_id: BoundedId
    version: PositiveInt
    name: MapName
    tile_size_px: PositiveInt
    width_tiles: PositiveInt
    height_tiles: PositiveInt
    ms_per_tile: PositiveInt
    tiled_map_url: StrictStr
    sectors: tuple[SectorSpec, ...]
    arenas: tuple[ArenaSpec, ...]
    spots: tuple[MapSpot, ...]


class GridMapManifest(MapPublicView):
    """Full authoritative grid manifest with collision and arena lookup matrices."""

    collision_grid: tuple[tuple[StrictInt, ...], ...]
    arena_grid: tuple[tuple[StrictStr | None, ...], ...]

    @cached_property
    def furniture_tiles(self) -> frozenset[tuple[int, int]]:
        return frozenset(
            (slot.x, slot.y) for spot in self.spots for slot in spot.slots if slot.endpoint_only
        )

    @model_validator(mode="after")
    def validate_invariants(self) -> GridMapManifest:
        sector_ids = {sector.sector_id for sector in self.sectors}
        if len(sector_ids) != len(self.sectors):
            raise ValueError("Duplicate sector_id in map manifest")
        arena_ids = {arena.arena_id for arena in self.arenas}
        if len(arena_ids) != len(self.arenas):
            raise ValueError("Duplicate arena_id in map manifest")
        for arena in self.arenas:
            if arena.sector_id not in sector_ids:
                raise ValueError(f"Arena {arena.arena_id} references unknown sector {arena.sector_id}")
        if len(self.collision_grid) != self.height_tiles:
            raise ValueError("collision_grid row count must match height_tiles")
        for row in self.collision_grid:
            if len(row) != self.width_tiles:
                raise ValueError("collision_grid column count must match width_tiles")
            if any(cell not in (0, 1) for cell in row):
                raise ValueError("collision_grid cells must be 0 or 1")
        if len(self.arena_grid) != self.height_tiles:
            raise ValueError("arena_grid row count must match height_tiles")
        for row in self.arena_grid:
            if len(row) != self.width_tiles:
                raise ValueError("arena_grid column count must match width_tiles")
            for cell in row:
                if cell is not None and cell not in arena_ids:
                    raise ValueError(f"arena_grid references unknown arena_id {cell}")
        spot_ids: set[str] = set()
        seen_slots: set[tuple[int, int]] = set()
        for spot in self.spots:
            if spot.location_id in spot_ids:
                raise ValueError(f"Duplicate spot location_id {spot.location_id}")
            spot_ids.add(spot.location_id)
            if spot.sector_id not in sector_ids:
                raise ValueError(f"Spot {spot.location_id} references unknown sector {spot.sector_id}")
            if spot.arena_id not in arena_ids:
                raise ValueError(f"Spot {spot.location_id} references unknown arena {spot.arena_id}")
            tx, ty = spot.tile.x, spot.tile.y
            if not (0 <= tx < self.width_tiles and 0 <= ty < self.height_tiles):
                raise ValueError(f"Spot {spot.location_id} tile out of bounds")
            if self.collision_grid[ty][tx] != 0:
                raise ValueError(f"Spot {spot.location_id} tile ({tx}, {ty}) is blocked")
            if self.arena_grid[ty][tx] != spot.arena_id:
                raise ValueError(f"Spot {spot.location_id} arena_id does not match arena_grid")
            expected_x = (tx + 0.5) * self.tile_size_px
            expected_y = (ty + 0.5) * self.tile_size_px
            if abs(spot.position.x - expected_x) > 1e-6 or abs(spot.position.y - expected_y) > 1e-6:
                raise ValueError(f"Spot {spot.location_id} pixel position does not match tile center")
            for slot in spot.slots:
                sx, sy = slot.x, slot.y
                if (sx, sy) in seen_slots:
                    raise ValueError(f"Spot {spot.location_id} has duplicate slot ({sx}, {sy})")
                seen_slots.add((sx, sy))
                if not (0 <= sx < self.width_tiles and 0 <= sy < self.height_tiles):
                    raise ValueError(f"Spot {spot.location_id} slot ({sx}, {sy}) out of bounds")
                if self.collision_grid[sy][sx] != 0:
                    raise ValueError(f"Spot {spot.location_id} slot ({sx}, {sy}) is blocked")
                if self.arena_grid[sy][sx] != spot.arena_id:
                    raise ValueError(f"Spot {spot.location_id} slot ({sx}, {sy}) arena_id does not match arena_grid")
        if self.furniture_tiles:
            self._validate_access(seen_slots)
        return self

    def _validate_access(self, slots: set[tuple[int, int]]) -> None:
        # A reachable seat cannot provide access to the next seat.
        ordinary = slots - self.furniture_tiles
        if ordinary:
            origin = min(ordinary)
        else:
            x, y = min(slots)
            origin = next((p for p in ((x-1, y), (x+1, y), (x, y-1), (x, y+1))
                           if self.is_walkable(*p) and p not in slots), None)
            if origin is None:
                raise ValueError("Furniture has no accessible aisle")
        queue = deque([origin])
        reached = {origin}
        while queue:
            x, y = queue.popleft()
            for tile in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
                if tile in reached or not self.is_walkable(*tile):
                    continue
                reached.add(tile)
                if tile not in self.furniture_tiles:
                    queue.append(tile)
        if slots - reached:
            raise ValueError(f"Unreachable without crossing furniture: {sorted(slots - reached)}")

    def spot_map(self) -> dict[str, MapSpot]:
        return {spot.location_id: spot for spot in self.spots}

    def spot(self, location_id: str) -> MapSpot | None:
        return self.spot_map().get(location_id)

    def in_bounds(self, tile_x: int, tile_y: int) -> bool:
        return 0 <= tile_x < self.width_tiles and 0 <= tile_y < self.height_tiles

    def is_walkable(self, tile_x: int, tile_y: int) -> bool:
        return self.in_bounds(tile_x, tile_y) and self.collision_grid[tile_y][tile_x] == 0

    def arena_at(self, tile_x: int, tile_y: int) -> str | None:
        if not self.in_bounds(tile_x, tile_y):
            return None
        return self.arena_grid[tile_y][tile_x]

    def tile_center(self, tile_x: int, tile_y: int) -> dict[str, float]:
        return {
            "x": (tile_x + 0.5) * self.tile_size_px,
            "y": (tile_y + 0.5) * self.tile_size_px,
        }

    def pixel_to_tile(self, x: float, y: float) -> tuple[int, int]:
        tx = max(0, min(self.width_tiles - 1, floor(x / self.tile_size_px)))
        ty = max(0, min(self.height_tiles - 1, floor(y / self.tile_size_px)))
        return tx, ty

    def enrich_position(self, x: float, y: float) -> dict[str, float | int | str | None]:
        tx, ty = self.pixel_to_tile(x, y)
        return {
            "x": float(x),
            "y": float(y),
            "tile_x": tx,
            "tile_y": ty,
            "arena_id": self.arena_at(tx, ty),
        }

    def summary(self) -> MapSummary:
        return MapSummary(
            map_id=self.map_id,
            version=self.version,
            name=self.name,
            width_tiles=self.width_tiles,
            height_tiles=self.height_tiles,
            tile_size_px=self.tile_size_px,
        )

    def public_view(self) -> MapPublicView:
        return MapPublicView(
            map_id=self.map_id,
            version=self.version,
            name=self.name,
            tile_size_px=self.tile_size_px,
            width_tiles=self.width_tiles,
            height_tiles=self.height_tiles,
            ms_per_tile=self.ms_per_tile,
            tiled_map_url=self.tiled_map_url,
            sectors=self.sectors,
            arenas=self.arenas,
            spots=self.spots,
        )


def _maps_root() -> Path:
    return Path(__file__).resolve().parents[1] / "assets" / "maps"


def _is_safe_map_id(map_id: str) -> bool:
    return bool(map_id) and len(map_id) <= 128 and "/" not in map_id and "\\" not in map_id and ".." not in map_id


@lru_cache(maxsize=16)
def load_map_manifest(map_id: str) -> GridMapManifest:
    if not _is_safe_map_id(map_id):
        raise MapNotFoundError(map_id)
    path = _maps_root() / map_id / "manifest.json"
    if not path.is_file():
        raise MapNotFoundError(map_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    manifest = GridMapManifest.model_validate(data)
    if manifest.map_id != map_id:
        raise ValueError(f"Manifest map_id mismatch: {manifest.map_id} != {map_id}")
    return manifest


def list_maps() -> tuple[MapSummary, ...]:
    root = _maps_root()
    if not root.is_dir():
        return ()
    summaries: list[MapSummary] = []
    for directory in sorted(root.iterdir(), key=lambda item: item.name):
        if directory.is_dir() and (directory / "manifest.json").is_file():
            summaries.append(load_map_manifest(directory.name).summary())
    return tuple(summaries)


def get_map_public_view(map_id: str) -> MapPublicView:
    return load_map_manifest(map_id).public_view()


def assign_initial_agent_positions(
    manifest: GridMapManifest,
    agents_cfg: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, float | int | str | None]]:
    """Deterministically stagger initial positions across spot slots by agent_id."""
    spots = manifest.spot_map()
    grouped: dict[str, list[str]] = {}
    for entry in agents_cfg:
        if not isinstance(entry, Mapping):
            continue
        agent_id = entry.get("agent_id")
        init_loc = entry.get("initial_location_id") or entry.get("location_id")
        if not isinstance(agent_id, str) or not isinstance(init_loc, str):
            continue
        if init_loc not in spots:
            continue
        grouped.setdefault(init_loc, []).append(agent_id)

    assigned: dict[str, dict[str, float | int | str | None]] = {}
    players = {a.get("agent_id") for a in agents_cfg if isinstance(a, Mapping) and a.get("tier") == "player"}
    for loc_id, agent_ids in grouped.items():
        spot = spots[loc_id]
        slots = spot.effective_slots()
        for idx, agent_id in enumerate(sorted(agent_ids, key=lambda aid: (aid in players, aid))):
            slot = slots[idx % len(slots)]
            center = manifest.tile_center(slot.x, slot.y)
            assigned[agent_id] = {
                "x": center["x"],
                "y": center["y"],
                "tile_x": slot.x,
                "tile_y": slot.y,
                "arena_id": spot.arena_id,
            }
    return assigned
