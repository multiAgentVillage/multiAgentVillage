export interface ObjectSettings {
  enabled: boolean;
  max_objects: number;
  allow_user_placement: boolean;
  allow_agent_pickup: boolean;
  allow_agent_hiding: boolean;
  enable_ai_reaction: boolean;
}

export type Tile = { x: number; y: number };
export type ObjectSelection = { tile?: Tile; placing: boolean };

export interface WorldObject {
  object_id: string;
  map_id?: string | null;
  version: number;
  name: string;
  description: string;
  portable: boolean;
  visibility: 'public' | 'room';
  tile_x: number | null;
  tile_y: number | null;
  arena_id: string | null;
  holder_id: string | null;
  hidden: boolean;
}

export type ObjectRequest = { request_id: string; schema_version: 1 } & (
  | { type: 'PlaceObject'; payload: Pick<WorldObject, 'name' | 'description' | 'visibility' | 'portable'>
      & { tile_x: number; tile_y: number } }
  | { type: 'RemoveObject'; payload: Pick<WorldObject, 'object_id' | 'version'> }
);
