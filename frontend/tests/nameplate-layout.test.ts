import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  estimateArenaLabelBox,
  estimateNameplateBox,
  resolveNameplateLayout,
} from '../src/features/workbench/map/nameplate-layout.ts';
import type { NameplateLayoutInput, NameplateRect } from '../src/features/workbench/map/nameplate-layout.ts';
import {
  buildOverlayContentSignature,
  formatCompactActivityBadge,
  sanitizeDisplayEmoji,
} from '../src/features/workbench/map/overlay-helpers.ts';

function overlaps(a: NameplateRect, b: NameplateRect): boolean {
  return !(
    a.x + a.width <= b.x
    || b.x + b.width <= a.x
    || a.y + a.height <= b.y
    || b.y + b.height <= a.y
  );
}

test('resolveNameplateLayout separates crowded agents at compact zoom and prioritizes selected agent', () => {
  const viewport = { width: 672, height: 468 };
  const compact = true;
  const names = [
    { id: 'agent-c', name: '陈宇', x: 320, y: 200, selected: false },
    { id: 'agent-a', name: '林夏', x: 322, y: 201, selected: false },
    { id: 'agent-b', name: '周宁', x: 320, y: 200, selected: true },
    { id: 'agent-d', name: '李沐', x: 325, y: 199, selected: false },
    { id: 'agent-e', name: '孙可', x: 318, y: 202, selected: false },
  ];

  const inputs: NameplateLayoutInput[] = names.map((n) => ({
    agentId: n.id,
    anchorX: n.x,
    anchorY: n.y,
    ...estimateNameplateBox(n.name, compact),
    selected: n.selected,
    compact,
    hasOverheadBadge: false,
  }));

  const placements = resolveNameplateLayout(inputs, viewport);
  assert.equal(placements.length, 5);

  // Selected agent gets placed first at the default bottom-center slot (zero offset).
  const selectedPlaced = placements.find((p) => p.agentId === 'agent-b');
  assert.ok(selectedPlaced);
  assert.equal(selectedPlaced.offsetX, 0);
  assert.equal(selectedPlaced.offsetY, 0);
  assert.equal(selectedPlaced.shifted, false);

  // Zero pairwise overlap among all 5 densely clustered nameplates.
  for (let i = 0; i < placements.length; i += 1) {
    const a = placements[i].rect;
    assert.ok(a.x >= 0 && a.x + a.width <= viewport.width);
    assert.ok(a.y >= 0 && a.y + a.height <= viewport.height);
    for (let j = i + 1; j < placements.length; j += 1) {
      assert.equal(
        overlaps(a, placements[j].rect),
        false,
        `nameplates ${placements[i].agentId} and ${placements[j].agentId} must not overlap`,
      );
    }
  }

  // Determinism check: identical outputs regardless of input array ordering (zero jitter).
  const reversedPlacements = resolveNameplateLayout([...inputs].reverse(), viewport);
  assert.deepEqual(reversedPlacements, placements);
});

test('resolveNameplateLayout shifts away from overlapping arena landmark labels when a close slot is free', () => {
  const viewport = { width: 672, height: 468 };
  const arenaBox = estimateArenaLabelBox('宿舍自习翼楼', true);
  // Arena label sits right where the default bottom-center nameplate would fall.
  const obstacle: NameplateRect = {
    x: 200 - arenaBox.width / 2,
    y: 300 + 6,
    width: arenaBox.width,
    height: arenaBox.height,
  };

  const inputs: NameplateLayoutInput[] = [{
    agentId: 'xu-an',
    anchorX: 200,
    anchorY: 300,
    ...estimateNameplateBox('许安', true),
    selected: false,
    compact: true,
    hasOverheadBadge: false,
  }];

  const [placed] = resolveNameplateLayout(inputs, viewport, [obstacle]);
  assert.equal(overlaps(placed.rect, obstacle), false);
  assert.equal(placed.shifted, true);
});

test('overlay content signature detects activityDescription changes even when emoji is unchanged or null', () => {
  const basePose = {
    agentId: 'a1',
    name: '陈宇',
    emoji: null as string | null,
    activityDescription: '在图书馆看书',
    selected: false,
    spriteKey: 'student-1',
  };

  const sig1 = buildOverlayContentSignature([basePose], [], 'labels-1');
  const sig2 = buildOverlayContentSignature([{ ...basePose, activityDescription: '整理社团活动提纲' }], [], 'labels-1');
  const sig3 = buildOverlayContentSignature([{ ...basePose, emoji: '📚', activityDescription: '在图书馆看书' }], [], 'labels-1');
  const sig4 = buildOverlayContentSignature([{ ...basePose, emoji: '📚', activityDescription: '在图书馆写读书笔记' }], [], 'labels-1');

  assert.notEqual(sig1, sig2);
  assert.notEqual(sig3, sig4);
  assert.equal(sig1, buildOverlayContentSignature([{ ...basePose }], [], 'labels-1'));
});

test('formatCompactActivityBadge truncates cleanly and preserves raw XSS tags as plain text', () => {
  assert.equal(formatCompactActivityBadge(''), '');
  assert.equal(formatCompactActivityBadge('   '), '');
  assert.equal(formatCompactActivityBadge('自习中'), '自习中');

  const truncated = formatCompactActivityBadge('在图书馆静谧研习间复习高等数学');
  assert.ok(truncated.endsWith('…'));
  assert.ok(truncated.length <= 7);

  const xss = formatCompactActivityBadge('<b>hi</b>');
  assert.equal(xss, '<b>hi</b>');
});

test('sanitizeDisplayEmoji keeps single emoji clusters and rejects dialogue text', () => {
  assert.equal(sanitizeDisplayEmoji('💬'), '💬');
  assert.equal(sanitizeDisplayEmoji('✍️'), '✍️');
  assert.equal(sanitizeDisplayEmoji('🧑‍💻'), '🧑‍💻');
  assert.equal(sanitizeDisplayEmoji('🎙'), '🎙');
  assert.equal(sanitizeDisplayEmoji('◈'), '◈');
  assert.equal(sanitizeDisplayEmoji('💬好的，9月8日七点见！'), '💬');
  assert.equal(sanitizeDisplayEmoji('🎉🎂'), '🎉');
  assert.equal(sanitizeDisplayEmoji('好的，9月8日七点见！'), null);
  assert.equal(sanitizeDisplayEmoji('12345'), null);
  assert.equal(sanitizeDisplayEmoji('<b>xss</b>'), null);
  assert.equal(sanitizeDisplayEmoji('   '), null);
  assert.equal(sanitizeDisplayEmoji(null), null);
});

test('resolveNameplateLayout separates 25 densely packed agents with zero overlap and respects priority', () => {
  const viewport = { width: 920, height: 560 };
  const compact = true;
  const inputs: NameplateLayoutInput[] = Array.from({ length: 25 }, (_, i) => {
    const isCore = i < 8;
    const isSelected = i === 12;
    const isTalking = i === 3;
    return {
      agentId: `agent-${String(i + 1).padStart(2, '0')}`,
      anchorX: 300 + (i % 5) * 42,
      anchorY: 200 + Math.floor(i / 5) * 28,
      ...estimateNameplateBox(`成员${i + 1}`, compact),
      selected: isSelected,
      compact,
      hasOverheadBadge: isCore,
      priority: isTalking ? 2 : isCore ? 1 : 0,
    };
  });

  const placements = resolveNameplateLayout(inputs, viewport);
  assert.equal(placements.length, 25);

  // Selected agent claims ideal slot first, followed by highest priority (talking > core > background)
  assert.equal(placements[0].agentId, 'agent-13');
  assert.equal(placements[1].agentId, 'agent-04');

  for (let i = 0; i < placements.length; i += 1) {
    const a = placements[i].rect;
    assert.ok(a.x >= 0 && a.x + a.width <= viewport.width);
    assert.ok(a.y >= 0 && a.y + a.height <= viewport.height);
    for (let j = i + 1; j < placements.length; j += 1) {
      assert.equal(
        overlaps(a, placements[j].rect),
        false,
        `25-agent nameplates ${placements[i].agentId} and ${placements[j].agentId} must not overlap`,
      );
    }
  }
});
