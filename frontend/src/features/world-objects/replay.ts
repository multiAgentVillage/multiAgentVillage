import type { DomainEvent } from '../../api/simulation.ts';
import type { WorldObject } from './types.ts';

export const objectEvents = ['ObjectPlaced', 'ObjectObserved', 'ObjectMoved', 'ObjectRemoved'] as const;

export function projectObject(objects: Map<string, WorldObject>, event: DomainEvent) {
  const p = event.payload;
  const id = p.object_id;
  if (typeof id !== 'string' || !id || event.type === 'ObjectObserved') return;
  if (event.type === 'ObjectRemoved') {
    objects.delete(id);
    return;
  }
  if (event.type !== 'ObjectPlaced' && event.type !== 'ObjectMoved') return;
  if (typeof p.name !== 'string' || typeof p.version !== 'number') return;
  objects.set(id, {
    object_id: id, version: p.version, name: p.name,
    ...(typeof p.map_id === 'string' ? { map_id: p.map_id } : {}),
    description: typeof p.description === 'string' ? p.description : '',
    portable: p.portable !== false, visibility: p.visibility === 'public' ? 'public' : 'room',
    holder_id: typeof p.holder_id === 'string' ? p.holder_id : null,
    arena_id: typeof p.arena_id === 'string' ? p.arena_id : null,
    hidden: p.hidden === true,
    tile_x: typeof p.tile_x === 'number' ? p.tile_x : null,
    tile_y: typeof p.tile_y === 'number' ? p.tile_y : null,
  });
}
