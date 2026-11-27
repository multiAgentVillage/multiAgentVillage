import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  estimateBubbleBox,
  resolveBubbleLayout,
} from '../src/features/workbench/map/bubble-layout.ts';
import type { BubbleLayoutInput, BubbleLayoutPlacement } from '../src/features/workbench/map/bubble-layout.ts';

function boxesOverlap(a: BubbleLayoutPlacement, b: BubbleLayoutPlacement): boolean {
  return !(
    a.x + a.width <= b.x
    || b.x + b.width <= a.x
    || a.y + a.height <= b.y
    || b.y + b.height <= a.y
  );
}

test('resolveBubbleLayout separates overlapping concurrent bubbles cleanly within the viewport', () => {
  const viewport = { width: 800, height: 500 };
  const sampleBox = estimateBubbleBox('社团读书会改到图书馆阅览大厅了，一起过去吧！', '陈宇');
  const inputs: BubbleLayoutInput[] = [
    { id: 'b1', agentId: 'a1', anchorX: 400, anchorY: 280, ...sampleBox, priority: 2, startedAtMs: 1000 },
    { id: 'b2', agentId: 'a2', anchorX: 410, anchorY: 282, ...sampleBox, priority: 1, startedAtMs: 1100 },
    { id: 'b3', agentId: 'a3', anchorX: 392, anchorY: 278, ...sampleBox, priority: 1, startedAtMs: 1200 },
    { id: 'b4', agentId: 'a4', anchorX: 405, anchorY: 285, ...sampleBox, priority: 1, startedAtMs: 1300 },
  ];

  const placements = resolveBubbleLayout(inputs, viewport);
  assert.equal(placements.length, 4);

  // Selected/highest-priority bubble gets placed first at the centered ideal slot.
  assert.equal(placements[0].id, 'b1');
  assert.equal(placements[0].tailSide, 'bottom');

  for (let i = 0; i < placements.length; i += 1) {
    const p = placements[i];
    assert.ok(p.x >= 0 && p.x + p.width <= viewport.width, `bubble ${p.id} must stay horizontally inside viewport`);
    assert.ok(p.y >= 0 && p.y + p.height <= viewport.height, `bubble ${p.id} must stay vertically inside viewport`);
    for (let j = i + 1; j < placements.length; j += 1) {
      assert.equal(
        boxesOverlap(p, placements[j]),
        false,
        `bubbles ${p.id} and ${placements[j].id} must not overlap`,
      );
    }
  }
});

test('resolveBubbleLayout clamps edge bubbles inside viewport bounds', () => {
  const viewport = { width: 640, height: 420 };
  const box = estimateBubbleBox('在地图最左上角发言。', '林夏');
  const placements = resolveBubbleLayout([
    { id: 'edge', agentId: 'a1', anchorX: 10, anchorY: 20, ...box, priority: 1, startedAtMs: 500 },
  ], viewport);

  assert.equal(placements.length, 1);
  assert.ok(placements[0].x >= 8);
  assert.ok(placements[0].y >= 8);
});
