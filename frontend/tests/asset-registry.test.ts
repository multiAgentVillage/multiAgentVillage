import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import {
  normalizeTiledMapData,
  resolveMapAssetSpec,
  resolveSpriteSheetSpec,
  spriteIdleFrame,
  spriteWalkFrames,
} from '../src/features/workbench/map/asset-registry.ts';
import type { TiledMapData } from '../src/features/workbench/map/asset-registry.ts';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, '..');

function readPngDimensions(filePath: string): { width: number; height: number } {
  const buf = fs.readFileSync(filePath);
  assert.deepEqual(
    [...buf.subarray(0, 8)],
    [137, 80, 78, 71, 13, 10, 26, 10],
    `${filePath} must have a valid PNG signature`,
  );
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
}

test('normalizeTiledMapData injects image metadata without mutating Stage 1 tiled.json', () => {
  const tiledPath = path.join(frontendRoot, 'public', 'maps', 'campus-grid-v1', 'tiled.json');
  const raw = JSON.parse(fs.readFileSync(tiledPath, 'utf-8')) as TiledMapData;
  const asset = resolveMapAssetSpec('campus-grid-v1');
  const normalized = normalizeTiledMapData(raw, asset);

  assert.equal(raw.tilesets[0].image, undefined);
  assert.equal(normalized.tilesets[0].name, 'campus-procedural-v1');
  assert.equal(normalized.tilesets[0].image, '/maps/campus-grid-v1/tileset.png');
  assert.equal(normalized.tilesets[0].imagewidth, 256);
  assert.equal(normalized.tilesets[0].imageheight, 32);
  assert.equal(normalized.width, 60);
  assert.equal(normalized.height, 40);
  assert.equal(normalized.layers.length, raw.layers.length);
});

test('sprite registry resolves known keys, computes 4-direction frames, and falls back safely', () => {
  const student = resolveSpriteSheetSpec('student-3');
  assert.equal(student.key, 'student-3');
  assert.equal(student.url, '/sprites/student-3.png');
  assert.equal(spriteIdleFrame(student, 'down'), 1);
  assert.equal(spriteIdleFrame(student, 'left'), 4);
  assert.equal(spriteIdleFrame(student, 'right'), 7);
  assert.equal(spriteIdleFrame(student, 'up'), 10);
  assert.deepEqual(spriteWalkFrames(student, 'right'), [6, 7, 8, 7]);

  assert.equal(resolveSpriteSheetSpec('non-existent-key').key, 'default');
  assert.equal(resolveSpriteSheetSpec(undefined).key, 'default');
  assert.equal(resolveSpriteSheetSpec(null).key, 'default');
});

test('generated pixel tileset and character spritesheet PNGs exist with exact contracted dimensions', () => {
  const tilesetPath = path.join(frontendRoot, 'public', 'maps', 'campus-grid-v1', 'tileset.png');
  assert.deepEqual(readPngDimensions(tilesetPath), { width: 256, height: 32 });

  const expectedSprites = ['default', ...Array.from({ length: 25 }, (_, i) => `student-${i + 1}`)];
  for (const key of expectedSprites) {
    const spritePath = path.join(frontendRoot, 'public', 'sprites', `${key}.png`);
    assert.deepEqual(readPngDimensions(spritePath), { width: 96, height: 128 });
    assert.equal(resolveSpriteSheetSpec(key).key, key);
  }
});
