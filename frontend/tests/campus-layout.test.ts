import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { test } from 'node:test';
import type { MapPublicView } from '../src/api/maps.ts';
import { activeSpots, campusLayers, groupsForMap, pointBounds, sharedPositions } from '../src/features/workbench/map/campus-layout.ts';

const raw = JSON.parse(readFileSync(new URL('../public/maps/campus-grid-v1/tiled.json', import.meta.url), 'utf8'));
const manifest = new URL('../../backend/app/assets/maps/campus-grid-v1/manifest.json', import.meta.url);

test('campus-grid-v1 matches the backend manifest, including every blocked tile', {
  skip: !existsSync(manifest) && 'Requires a checkout with the backend manifest',
}, () => {
  const info = JSON.parse(readFileSync(manifest, 'utf8'));
  const layers = campusLayers(raw, info);
  assert.deepEqual(layers.collision.map(n => Number(n !== 0)), info.collision_grid.flat());
  assert.deepEqual([info.width_tiles, info.height_tiles, info.tile_size_px], [60, 40, 32]);
  assert.deepEqual([groupsForMap(info, info.spots).length, info.arenas.length, info.spots.length], [6, 11, 26]);
});

// Keep the remaining tests runnable even in a frontend-only checkout.
const info: MapPublicView = {
  map_id: 'campus-grid-v1', name: '校园', version: 1, tile_size_px: 32, ms_per_tile: 350,
  width_tiles: 60, height_tiles: 40, tiled_map_url: '', arenas: [],
  sectors: [{ sector_id: 'teaching-building', name: '教学楼' }, { sector_id: 'library', name: '图书馆' }],
  spots: [{
    location_id: 'lecture-podium', name: '阶梯教室讲台', sector_id: 'teaching-building',
    object_name: '讲台', arena_id: 'lecture-hall', tile: { x: 7, y: 5 }, position: { x: 240, y: 176 },
    capacity: 2, default_tags: [],
  }],
};
function oneSpot() {
  const tiled = structuredClone(raw);
  const layer = tiled.layers.find((l: { name: string }) => l.name === 'spots');
  layer.objects = layer.objects.filter((p: { name: string }) => p.name === 'lecture-podium');
  return tiled;
}

test('incomplete, mismatched and blocked maps are rejected before drawing', () => {
  const tiled = oneSpot();
  campusLayers(tiled, info);
  assert.throws(() => campusLayers(raw, info), /列表/);
  assert.throws(() => campusLayers(tiled, { ...info, version: 2 }), /版本/);
  assert.throws(() => campusLayers(tiled, { ...info, height_tiles: 41 }), /尺寸/);
  assert.throws(() => campusLayers({ ...tiled, layers: [] }, info), /图层/);
  for (const change of [{ arena_id: 'other' }, { tile: { x: 1, y: 5 } }, { position: { x: 0, y: 0 } }]) {
    assert.throws(() => campusLayers(tiled, { ...info, spots: [{ ...info.spots[0], ...change }] }), /不匹配/);
  }
  tiled.layers.find((l: { name: string }) => l.name === 'collision').data[5 * 60 + 7] = 1;
  assert.throws(() => campusLayers(tiled, info), /不匹配/);
});

test('location visibility follows the current run, including closed places and partial configurations', () => {
  const spot = info.spots[0];
  assert.deepEqual(activeSpots(info, { locations: [] }), []);
  const selected = activeSpots(info, { locations: [{ ...spot, name: '讲台', is_open: false }] });
  assert.equal(selected[0].name, '讲台');
  assert.equal(spot.name, '阶梯教室讲台');
  assert.deepEqual(groupsForMap(info, selected).map(g => g.name), ['教学楼']);
  assert.deepEqual(pointBounds(selected), { left: 240, top: 176, right: 240, bottom: 176 });
});

test('shared spots show a single count and keep the selected resident in front', () => {
  const agent = { x: 240, y: 176, moving: false, selected: false, tier: 'core' as const, agentId: 'a' };
  const group = [agent, { ...agent, agentId: 'b', tier: 'background' as const, selected: true },
    { ...agent, agentId: 'c', moving: true }, { ...agent, x: 272, agentId: 'd' }];
  assert.deepEqual([...sharedPositions(group)], [['b', 2]]);
  assert.equal(group[1].x, 240);
});
