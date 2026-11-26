import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { MoveAction } from '../src/api/simulation.ts';
import {
  advanceDisplayClock, displayTurnPosition, movePosition, moveTime, prepareDisplayTurn,
  startDisplayClock, syncDisplayClock, unfinishedArrival,
} from '../src/features/workbench/map-motion.ts';

const move: MoveAction = {
  action_id: 'move-1', type: 'MOVE', from_location_id: 'teaching', to_location_id: 'hall',
  started_at_ms: 5300, ends_at_ms: 15300,
  segments: [
    { route_id: 'faster-edge', duration_ms: 3000, path: [{ x: 0, y: 0 }, { x: 300, y: 0 }, { x: 300, y: 100 }] },
    { route_id: 'slower-edge', duration_ms: 7000, path: [{ x: 300, y: 100 }, { x: 500, y: 100 }] },
  ],
};

test('selects an edge by duration and interpolates its unequal legs by distance', () => {
  assert.deepEqual(movePosition(move, 6800), { x: 200, y: 0 });
  assert.deepEqual(movePosition(move, 8300), { x: 300, y: 100 });
  assert.deepEqual(movePosition(move, 11800), { x: 400, y: 100 });
});

test('clamps before the real application time and after the arrival deadline', () => {
  assert.deepEqual(movePosition(move, 5000), { x: 0, y: 0 });
  assert.deepEqual(movePosition(move, 30_000), { x: 500, y: 100 });
});

test('irregular server snapshots do not snap the clock or reverse a moving marker', () => {
  let clock = startDisplayClock({ simTimeMs: 5300, receivedAtMs: 0, speed: 1 });
  const samples = new Map<number, number>([
    [160, 5300], // Another request observes the previous committed tick.
    [320, 5550],
    [480, 6020], // A request observes unexpectedly advanced simulation time.
    [640, 5550], // Ignore a late, older sample.
    [800, 6020],
  ]);
  for (let now = 16; now <= 1200; now += 16) {
    const previous = clock.timeMs;
    const simTimeMs = samples.get(now);
    if (simTimeMs !== undefined) {
      clock = syncDisplayClock(clock, { simTimeMs, receivedAtMs: now, speed: 1 });
      assert.equal(clock.timeMs, previous);
      if (now === 640) assert.equal(clock.sample.simTimeMs, 6020);
    }
    clock = advanceDisplayClock(clock, now);
    assert.ok(clock.timeMs - previous >= 13.59 && clock.timeMs - previous <= 18.41);
  }
});

test('continue to the endpoint only for an authoritative arrival while the display is still behind', () => {
  const visual = { action: move, startsOnDisplayMs: move.started_at_ms };
  const arrived = { action: null, location_id: move.to_location_id };
  const stopping = { action: null, location_id: null };
  assert.equal(unfinishedArrival(visual, arrived, 15_500, 15_200), visual);
  assert.equal(unfinishedArrival(visual, arrived, 15_500, 15_300), undefined);
  assert.equal(unfinishedArrival(visual, arrived, 15_200, 15_000), undefined);
  assert.equal(unfinishedArrival(visual, stopping, 15_500, 15_200), undefined);
  assert.equal(unfinishedArrival(visual, { ...arrived, action: move }, 15_500, 15_200), undefined);
});

test('a late action starts at the origin and catches up gradually even while another actor is moving', () => {
  const visual = { action: move, startsOnDisplayMs: 6200 };
  assert.equal(moveTime(visual, 6200), move.started_at_ms);
  assert.deepEqual(movePosition(move, moveTime(visual, 6200)), { x: 0, y: 0 });
  assert.ok(moveTime(visual, 6216) - move.started_at_ms <= 18.4);
  assert.equal(moveTime(visual, 12_300), 12_300);
});

test('a redirect joins the old displayed pose to the authoritative turn point in both directions', () => {
  const old = { action: move, startsOnDisplayMs: move.started_at_ms };
  const next = { ...move, action_id: 'redirect', replaces_action_id: move.action_id, started_at_ms: 6300 };
  for (const displayTime of [6200, 6500]) {
    const turn = prepareDisplayTurn(old, next, displayTime);
    assert.ok(turn);
    assert.deepEqual(displayTurnPosition(turn, displayTime), movePosition(move, displayTime));
    assert.deepEqual(displayTurnPosition(turn, turn.endsOnDisplayMs), movePosition(move, next.started_at_ms));
    assert.ok(turn.endsOnDisplayMs > displayTime);
  }
});
