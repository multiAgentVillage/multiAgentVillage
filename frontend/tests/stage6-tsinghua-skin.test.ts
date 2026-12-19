import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import type { MapPublicView } from '../src/api/maps.ts';
import {
  resolveActiveSkin,
  resolveMapAssetSpec,
  resolveMapSkinConfig,
  resolveSpriteSheetSpec,
  spritePortraitStyle,
} from '../src/features/workbench/map/asset-registry.ts';
import type { ExternalSkinManifest } from '../src/features/workbench/map/asset-registry.ts';
import { estimateBubbleBox, resolveBubbleLayout } from '../src/features/workbench/map/bubble-layout.ts';
import { PHASER_DEPTH } from '../src/features/workbench/map/CampusPhaserScene.ts';
import { resolveTooltipPlacement, TOOLTIP_FLIP_TOP_THRESHOLD_PX } from '../src/features/workbench/map/overlay-helpers.ts';
import { assignInitialSlotPositions } from '../src/features/workbench/replay/replay-projector.ts';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '../..');

const MOCK_HANA_MANIFEST: ExternalSkinManifest = {
  skin_id: 'hana',
  version: 4,
  maps: {
    'tsinghua-grid-v1': {
      base_url: '/skins/hana/maps/tsinghua-grid-v1/base.png',
      foreground_url: '/skins/hana/maps/tsinghua-grid-v1/foreground.png',
      water_frames_url: '/skins/hana/maps/tsinghua-grid-v1/water-frames.png',
      water_frame_count: 8,
      water_fps: 6,
      water_tiles: [[12, 24], [13, 24]],
      waterfall_frames_url: '/skins/hana/maps/tsinghua-grid-v1/waterfall-frames.png',
      waterfall_frame_count: 4,
      waterfall_frame_width: 64,
      waterfall_frame_height: 128,
      waterfall_fps: 7,
      waterfall_tile: [7, 21],
    },
  },
  sprites: {
    frame_width: 40,
    frame_height: 40,
    columns: 8,
    idle_column: 0,
    fps: 10,
    keys: {
      default: '/skins/hana/sprites/default.png',
      'student-1': '/skins/hana/sprites/student-1.png',
      'student-2': '/skins/hana/sprites/student-2.png',
    },
  },
};

test('dual-track skin resolves Hana when manifest present and degrades cleanly on ?skin=default or null', () => {
  const activeHana = resolveActiveSkin({ search: '', manifest: MOCK_HANA_MANIFEST });
  assert.equal(activeHana.mode, 'hana');
  assert.equal(resolveMapSkinConfig('tsinghua-grid-v1', { search: '', manifest: MOCK_HANA_MANIFEST })?.water_frame_count, 8);
  assert.equal(resolveMapSkinConfig('campus-grid-v1', { search: '', manifest: MOCK_HANA_MANIFEST }), null);

  const hanaSprite = resolveSpriteSheetSpec('student-1', { search: '', manifest: MOCK_HANA_MANIFEST });
  assert.equal(hanaSprite.frameWidth, 40);
  assert.equal(hanaSprite.frameHeight, 40);
  assert.equal(hanaSprite.columns, 8);
  assert.equal(hanaSprite.idleColumn, 0);
  assert.equal(hanaSprite.frameRate, 10);
  assert.equal(hanaSprite.url, '/skins/hana/sprites/student-1.png');

  // Force open-source fallback via ?skin=default
  const forcedDefault = resolveActiveSkin({ search: '?skin=default', manifest: MOCK_HANA_MANIFEST });
  assert.equal(forcedDefault.mode, 'default');
  assert.equal(resolveMapSkinConfig('tsinghua-grid-v1', { search: '?skin=default', manifest: MOCK_HANA_MANIFEST }), null);

  const defaultSprite = resolveSpriteSheetSpec('student-1', { search: '?skin=default', manifest: MOCK_HANA_MANIFEST });
  assert.equal(defaultSprite.frameWidth, 32);
  assert.equal(defaultSprite.frameHeight, 32);
  assert.equal(defaultSprite.columns, 3);
  assert.equal(defaultSprite.idleColumn, 1);
  assert.equal(defaultSprite.frameRate, 8);
  assert.equal(defaultSprite.url, '/sprites/student-1.png');

  // Null manifest (CI / public GitHub clone without external skin) falls back safely
  const absent = resolveActiveSkin({ search: '', manifest: null });
  assert.equal(absent.mode, 'default');
  assert.equal(resolveSpriteSheetSpec('unknown-key', { search: '', manifest: null }).url, '/sprites/default.png');
});

test('spritePortraitStyle computes exact background-size and front-idle crop for 8x4 and 3x4 sheets', () => {
  const hanaSpec = resolveSpriteSheetSpec('student-1', { search: '', manifest: MOCK_HANA_MANIFEST });
  const hanaStyle = spritePortraitStyle(hanaSpec);
  assert.equal(hanaStyle.backgroundImage, 'url("/skins/hana/sprites/student-1.png")');
  assert.equal(hanaStyle.backgroundSize, '800% 400%');
  assert.equal(hanaStyle.backgroundPosition, '0% 0%');

  const defaultSpec = resolveSpriteSheetSpec('student-1', { search: '?skin=default', manifest: MOCK_HANA_MANIFEST });
  const defaultStyle = spritePortraitStyle(defaultSpec);
  assert.equal(defaultStyle.backgroundImage, 'url("/sprites/student-1.png")');
  assert.equal(defaultStyle.backgroundSize, '300% 400%');
  assert.equal(defaultStyle.backgroundPosition, '50% 0%');
});

test('tsinghua-grid-v1 public Tiled map, tileset, and open-source landmarks exist and sync with backend manifest', () => {
  const manifestPath = path.join(repoRoot, 'backend/app/assets/maps/tsinghua-grid-v1/manifest.json');
  const tiledPath = path.join(repoRoot, 'frontend/public/maps/tsinghua-grid-v1/tiled.json');
  const tilesetPath = path.join(repoRoot, 'frontend/public/maps/tsinghua-grid-v1/tileset.png');

  assert.ok(fs.existsSync(manifestPath), 'backend manifest.json must exist');
  assert.ok(fs.existsSync(tiledPath), 'frontend tiled.json must exist');
  assert.ok(fs.existsSync(tilesetPath), 'frontend tileset.png must exist');

  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf-8'));
  const tiled = JSON.parse(fs.readFileSync(tiledPath, 'utf-8'));
  assert.equal(tiled.width, manifest.width_tiles);
  assert.equal(tiled.height, manifest.height_tiles);
  assert.equal(manifest.spots.length, 54);
  const spots = (manifest as MapPublicView).spots;
  const slots = spots.flatMap(spot => spot.slots ?? []);
  assert.equal(slots.length, 259);
  assert.equal(slots.filter(slot => slot.facing).length, 129);
  const objects = tiled.layers.find((layer: { name: string }) => layer.name === 'spots').objects;
  for (const spot of spots) {
    const obj = objects.find((item: { name: string }) => item.name === spot.location_id);
    const prop = obj.properties.find((p: { name: string }) => p.name === 'slots');
    assert.deepEqual(JSON.parse(prop.value), spot.slots);
  }

  const asset = resolveMapAssetSpec('tsinghua-grid-v1');
  assert.equal(asset.tilesetName, 'tsinghua-procedural-v1');
  assert.equal(tiled.tilesets[0].tilecount, asset.tileCount);
  assert.equal(tiled.tilesets[0].columns, asset.tilesetColumns);
  const png = fs.readFileSync(tilesetPath);
  assert.equal(png.readUInt32BE(16), asset.tilesetColumns * asset.tileWidth);
  assert.equal(png.readUInt32BE(20), Math.ceil(asset.tileCount / asset.tilesetColumns) * asset.tileHeight);
  assert.ok(asset.landmarks && asset.landmarks.length === 3);
  for (const lm of asset.landmarks) {
    assert.ok(fs.existsSync(path.join(repoRoot, 'frontend/public', lm.base_url)), `Missing landmark ${lm.base_url}`);
    if (lm.foreground_url) {
      assert.ok(fs.existsSync(path.join(repoRoot, 'frontend/public', lm.foreground_url)), `Missing landmark fg ${lm.foreground_url}`);
    }
  }
});

test('assignInitialSlotPositions matches backend deterministic staggering and leaves Dorm 303 reserved bed empty', () => {
  const manifestPath = path.join(repoRoot, 'backend/app/assets/maps/tsinghua-grid-v1/manifest.json');
  const map = JSON.parse(fs.readFileSync(manifestPath, 'utf-8')) as MapPublicView;

  const assigned = assignInitialSlotPositions(map, [
    { agent_id: 'tang-mo', initial_location_id: 'dorm-303-beds' },
    { agent_id: 'bai-lu', initial_location_id: 'dorm-303-beds' },
    { agent_id: 'song-qi', initial_location_id: 'dorm-303-beds' },
  ]);

  assert.deepEqual([assigned['bai-lu'].tile_x, assigned['bai-lu'].tile_y], [74, 4]);
  assert.deepEqual([assigned['song-qi'].tile_x, assigned['song-qi'].tile_y], [76, 4]);
  assert.deepEqual([assigned['tang-mo'].tile_x, assigned['tang-mo'].tile_y], [80, 4]);
  assert.equal(assigned['bai-lu'].x, (74 + 0.5) * 32);
  assert.equal(assigned['bai-lu'].y, (4 + 0.5) * 32);

  const unicode = assignInitialSlotPositions(map, ['𠀀', 'Ａ', 'x'].map((agent_id) => ({
    agent_id, initial_location_id: 'dorm-303-beds',
  })));
  assert.equal(unicode['Ａ'].tile_x, 76);
  assert.equal(unicode['𠀀'].tile_x, 80);

  // Legacy map spot without slots falls back to spot.tile
  const legacyMap: MapPublicView = {
    map_id: 'legacy-test',
    version: 1,
    name: 'Legacy',
    width_tiles: 10,
    height_tiles: 10,
    tile_size_px: 32,
    ms_per_tile: 350,
    tiled_map_url: '/maps/legacy/tiled.json',
    sectors: [{ sector_id: 's1', name: 'S1' }],
    arenas: [{ arena_id: 'a1', sector_id: 's1', name: 'A1', indoor: true }],
    spots: [
      {
        location_id: 'spot-1',
        name: 'Spot 1',
        sector_id: 's1',
        arena_id: 'a1',
        object_name: 'desk',
        tile: { x: 3, y: 4 },
        position: { x: 112, y: 144 },
        capacity: null,
        default_tags: [],
      },
    ],
  };
  const legacyAssigned = assignInitialSlotPositions(legacyMap, [
    { agent_id: 'a', initial_location_id: 'spot-1' },
    { agent_id: 'b', initial_location_id: 'spot-1' },
  ]);
  assert.deepEqual([legacyAssigned.a.tile_x, legacyAssigned.a.tile_y], [3, 4]);
  assert.deepEqual([legacyAssigned.b.tile_x, legacyAssigned.b.tile_y], [3, 4]);
});

test('a top-edge dormitory bubble avoids all nameplates even after viewport clamping', () => {
  const viewport = { width: 640, height: 360 };
  const plates = Array.from({ length: 9 }, (_, i) => ({
    x: 410 + (i % 3) * 49, y: 33 + Math.floor(i / 3) * 22, width: 45, height: 18,
  }));
  const bubble = { id: 'talk', agentId: 'bai-lu', anchorX: 540, anchorY: 36,
    width: 228, height: 92, priority: 1, startedAtMs: 0 };
  const [box] = resolveBubbleLayout([bubble], viewport, plates);
  assert.ok(box);
  assert.ok(plates.every((p) => p.x + p.width <= box.x || p.x >= box.x + box.width
    || p.y + p.height <= box.y || p.y >= box.y + box.height));
  assert.deepEqual(resolveBubbleLayout([bubble], viewport, [{ x: 0, y: 0, ...viewport }]), []);
});

test('multi-res bubble width cap, top-edge tooltip flip, and Phaser depth reserve bands hold', () => {
  const longText = '这是一条用于验证窄画布宽度上限的较长校园对话测试文本，确保不会把画布撑爆或遮挡角色。';
  const wideBox = estimateBubbleBox(longText, '沈知行', 1200);
  const narrowBox = estimateBubbleBox(longText, '沈知行', 360);
  assert.equal(wideBox.width, 228);
  assert.ok(narrowBox.width <= Math.floor(360 * 0.44), `Expected narrow bubble <= 158, got ${narrowBox.width}`);
  assert.ok(narrowBox.width >= 132);

  assert.equal(resolveTooltipPlacement(TOOLTIP_FLIP_TOP_THRESHOLD_PX - 1), 'bottom');
  assert.equal(resolveTooltipPlacement(TOOLTIP_FLIP_TOP_THRESHOLD_PX), 'top');
  assert.equal(resolveTooltipPlacement(240), 'top');

  // Verify Stage 7 & Stage 8 Phaser depth bands remain strictly ordered
  assert.equal(PHASER_DEPTH.SELECTION_RING, 95);
  assert.deepEqual([PHASER_DEPTH.WORLD_OBJECTS_MIN, PHASER_DEPTH.WORLD_OBJECTS_MAX], [70, 89]);
  assert.deepEqual([PHASER_DEPTH.DAY_NIGHT_MIN, PHASER_DEPTH.DAY_NIGHT_MAX], [5000, 5999]);
  assert.ok(PHASER_DEPTH.WATER < PHASER_DEPTH.MAP_BASE);
  assert.ok(PHASER_DEPTH.MAP_BASE < PHASER_DEPTH.WATERFALL);
  assert.ok(PHASER_DEPTH.WATERFALL < PHASER_DEPTH.LANDMARK_BASE);
  assert.ok(PHASER_DEPTH.LANDMARK_BASE < PHASER_DEPTH.WORLD_OBJECTS_MIN);
  assert.ok(PHASER_DEPTH.WORLD_OBJECTS_MIN < PHASER_DEPTH.WORLD_OBJECTS_MAX);
  assert.ok(PHASER_DEPTH.WORLD_OBJECTS_MAX < PHASER_DEPTH.SPOT_RING);
  assert.ok(PHASER_DEPTH.SPOT_RING < PHASER_DEPTH.SELECTION_RING);
  assert.ok(PHASER_DEPTH.SELECTION_RING < PHASER_DEPTH.ENTITY_Y_BASE);
  assert.ok(PHASER_DEPTH.ENTITY_Y_BASE < PHASER_DEPTH.MAP_FOREGROUND);
  assert.ok(PHASER_DEPTH.MAP_FOREGROUND < PHASER_DEPTH.DAY_NIGHT_MIN);
  assert.ok(PHASER_DEPTH.DAY_NIGHT_MIN < PHASER_DEPTH.DAY_NIGHT_MAX);
});
