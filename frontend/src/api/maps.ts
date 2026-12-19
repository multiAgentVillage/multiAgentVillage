import { jsonRequest } from './simulation';

export interface MapSummary {
  map_id: string;
  version: number;
  name: string;
  width_tiles: number;
  height_tiles: number;
  tile_size_px: number;
}

export interface SectorSpec {
  sector_id: string;
  name: string;
}

export interface ArenaSpec {
  arena_id: string;
  sector_id: string;
  name: string;
  indoor: boolean;
}

export interface MapSlot {
  x: number;
  y: number;
  kind?: 'bed' | 'chair' | 'auditorium_seat' | 'sofa' | 'bench' | 'standing' | 'free' | null;
  facing?: 'up' | 'down' | 'left' | 'right' | null;
}

export interface MapSpot {
  location_id: string;
  name: string;
  sector_id: string;
  arena_id: string;
  object_name: string;
  tile: { x: number; y: number };
  position: { x: number; y: number };
  capacity: number | null;
  default_tags: string[];
  slots?: MapSlot[];
  info_text?: string | null;
}

export interface MapPublicView extends MapSummary {
  ms_per_tile: number;
  tiled_map_url: string;
  sectors: SectorSpec[];
  arenas: ArenaSpec[];
  spots: MapSpot[];
}

export const listMaps = (signal?: AbortSignal) =>
  jsonRequest<{ items: MapSummary[] }>('/maps', { signal });

export const getMap = (mapId: string, signal?: AbortSignal) =>
  jsonRequest<MapPublicView>(`/maps/${encodeURIComponent(mapId)}`, { signal });
