"""Cached static distances. Slot selection and actual motion remain world decisions."""
from functools import lru_cache

from app.domain.maps import load_map_manifest
from app.domain.movement import grid_astar


@lru_cache(maxsize=16384)
def distance(map_id: str, tile: tuple[int, int], location_id: str) -> int | None:
    manifest = load_map_manifest(map_id)
    spot = manifest.spot(location_id)
    if not spot:
        return None
    path = grid_astar(manifest, tile, (spot.tile.x, spot.tile.y))
    return len(path) - 1 if path else None


@lru_cache(maxsize=16)
def sector_distances(map_id: str):
    manifest = load_map_manifest(map_id)
    representatives = [next(s for s in manifest.spots if s.sector_id == zone.sector_id)
                       for zone in manifest.sectors if any(s.sector_id == zone.sector_id for s in manifest.spots)]
    return tuple((spot.sector_id, tuple(distance(map_id, (spot.tile.x, spot.tile.y), dest.location_id)
                                        for dest in representatives)) for spot in representatives)
