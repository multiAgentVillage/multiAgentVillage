import assert from 'node:assert/strict';
import { test } from 'node:test';
import { groundObjects, objectTile, ObjectRenderer } from '../src/features/world-objects/ObjectRenderer.ts';
import type { WorldObject } from '../src/features/world-objects/types.ts';

const grid = { map_id: 'small', width_tiles: 12, height_tiles: 9, tile_size_px: 24 };
const item: WorldObject = {
  object_id: 'a', map_id: 'small', name: '证件', description: '', version: 1, portable: true,
  tile_x: 2, tile_y: 3, arena_id: 'west', holder_id: null, hidden: false, visibility: 'room',
};

test('Stage 8 reads tile size and bounds from the current map', () => {
  assert.deepEqual(objectTile(grid, 48, 72), { x: 2, y: 3 });
  assert.deepEqual(objectTile({ ...grid, tile_size_px: 12 }, 48, 72), { x: 4, y: 6 });
  assert.equal(objectTile(grid, -1, 2), null);
  assert.equal(objectTile(grid, 288, 2), null);
  assert.equal(objectTile(grid, 20, 216), null);
  assert.deepEqual(groundObjects([item, { ...item, holder_id: 'a' }, { ...item, map_id: 'other' }], 'small'), [item]);
});

test('Stage 8 layer is lazy, does not retain stale hits, and resets cleanly', () => {
  let allocations = 0;
  let clears = 0;
  const graphics = {
    clear() { clears++; return this; },
    fillStyle() { return this; },
    fillEllipse() { return this; },
    fillRect() { return this; },
  };
  const create = () => { allocations++; return graphics as unknown as ReturnType<Parameters<ObjectRenderer['sync']>[2]>; };
  const layer = new ObjectRenderer();
  layer.sync(grid, undefined, create);
  assert.equal(allocations, 0);
  assert.equal(layer.hit(48, 72), null);
  assert.deepEqual(layer.hit(48, 72, true), { x: 2, y: 3 });
  const objects = [item];
  layer.sync(grid, objects, create);
  layer.sync(grid, objects, create);
  assert.equal(allocations, 1);
  assert.equal(clears, 1);
  assert.deepEqual(layer.hit(48, 72), { x: 2, y: 3 });
  layer.sync({ ...grid, map_id: 'elsewhere' }, objects, create);
  assert.equal(layer.hit(48, 72), null);
  layer.sync(grid, [], create);
  assert.equal(layer.hit(48, 72), null);
  layer.reset();
  assert.equal(layer.hit(48, 72, true), null);
});
