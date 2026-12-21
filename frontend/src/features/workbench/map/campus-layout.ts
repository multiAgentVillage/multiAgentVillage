import type { MapPublicView, MapSpot } from '../../../api/maps.ts';
import type { RunState } from '../../../api/simulation.ts';
import type { TiledMapData } from './asset-registry.ts';
import type { ResolvedAgentPose } from './types.ts';

type Property = { name: string; value: unknown };
type TileLayer = { name: string; type: string; data?: number[]; objects?: Array<{
  name: string; type: string; x: number; y: number; properties: Property[];
}> };

export function campusLayers(raw: TiledMapData, info: MapPublicView) {
  const props = new Map((raw.properties as Property[] ?? []).map(p => [p.name, p.value]));
  if (props.get('map_id') !== info.map_id || props.get('manifest_version') !== info.version) {
    throw new Error('地图版本与服务端不一致，请更新地图资源。');
  }
  if (info.width_tiles !== raw.width || info.height_tiles !== raw.height ||
      raw.tilewidth !== info.tile_size_px || raw.tileheight !== info.tile_size_px) {
    throw new Error('地图尺寸与服务端不一致，请更新地图资源。');
  }
  const layers = raw.layers as TileLayer[];
  function cells(name: string) {
    const data = layers.find(layer => layer.name === name && layer.type === 'tilelayer')?.data;
    if (!data || data.length !== raw.width * raw.height) throw new Error(`地图图层缺失或不完整：${name}`);
    return data;
  }
  const ground = cells('ground');
  const walls = cells('walls');
  const furniture = cells('furniture');
  const collision = cells('collision');
  const points = layers.find(layer => layer.name === 'spots')?.objects ?? [];
  const byId = new Map(points.map(point => [point.name, point]));
  if (points.length !== info.spots.length || byId.size !== info.spots.length ||
      new Set(info.spots.map(s => s.location_id)).size !== points.length) {
    throw new Error('地图资源和服务端的地点列表不一致。');
  }
  for (const spot of info.spots) {
    const point = byId.get(spot.location_id);
    const { x, y } = spot.tile;
    if (!point || point.type !== spot.arena_id || point.x !== spot.position.x || point.y !== spot.position.y
      || point.properties?.find(p => p.name === 'sector_id')?.value !== spot.sector_id
      || !Number.isInteger(x) || !Number.isInteger(y)
      || x < 0 || x >= raw.width || y < 0 || y >= raw.height
      || point.x !== (x + 0.5) * raw.tilewidth || point.y !== (y + 0.5) * raw.tileheight
      || collision[y * raw.width + x] !== 0) {
      throw new Error(`地点与地图资源不匹配：${spot.name}`);
    }
  }
  return { ground, walls, furniture, collision };
}

// A run may select only a subset of a map's spots. Never offer an absent location.
export function activeSpots(info: MapPublicView, run: Pick<RunState, 'locations'>): MapSpot[] {
  const names = new Map(run.locations.map(loc => [loc.location_id, loc.name]));
  return info.spots.filter(spot => names.has(spot.location_id)).map(spot => {
    const name = names.get(spot.location_id);
    return name && name !== spot.name ? { ...spot, name } : spot;
  });
}

export function groupsForMap(info: MapPublicView, spots: MapSpot[]) {
  return info.sectors.map(sector => ({
    ...sector,
    spots: spots.filter(s => s.sector_id === sector.sector_id),
  })).filter(group => group.spots.length > 0);
}

export function pointBounds(spots: Pick<MapSpot, 'position'>[]) {
  const xs = spots.map(spot => spot.position.x);
  const ys = spots.map(spot => spot.position.y);
  return {
    left: Math.min(...xs), top: Math.min(...ys),
    right: Math.max(...xs), bottom: Math.max(...ys),
  };
}

// Mark a shared position once. Leave backend positions unchanged even at full occupancy.
type Occupant = Pick<ResolvedAgentPose, 'x' | 'y' | 'moving' | 'agentId' | 'selected' | 'tier'>;
export function sharedPositions(poses: Occupant[]) {
  const groups = new Map<string, Occupant[]>();
  for (const pose of poses) {
    if (pose.moving) continue;
    const key = `${pose.x},${pose.y}`;
    const group = groups.get(key);
    if (group) group.push(pose);
    else groups.set(key, [pose]);
  }
  const counts = new Map<string, number>();
  for (const group of groups.values()) {
    if (group.length < 2) continue;
    const front = group.find(p => p.selected) ?? group.find(p => p.tier === 'core') ?? group[0];
    counts.set(front.agentId, group.length);
  }
  return counts;
}
