import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { MoveAction, RunState } from '../src/api/simulation.ts';
import type { MapPublicView } from '../src/api/maps.ts';
import {
  advanceDisplayClock, displayTurnPose, displayTurnPosition, movePose, movePosition, moveTime, prepareDisplayTurn,
  resolveDirection, startDisplayClock, syncDisplayClock, unfinishedArrival,
} from '../src/features/workbench/map-motion.ts';
import { CampusMotionEngine } from '../src/features/workbench/map/motion-engine.ts';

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

test('movePose resolves 4-way facing along orthogonal legs and preserves fallback on zero delta', () => {
  assert.equal(resolveDirection(32, 0), 'right');
  assert.equal(resolveDirection(-32, 0), 'left');
  assert.equal(resolveDirection(0, 32), 'down');
  assert.equal(resolveDirection(0, -32), 'up');
  assert.equal(resolveDirection(0, 0, 'left'), 'left');

  const leg1 = movePose(move, 6800);
  assert.deepEqual(leg1, { x: 200, y: 0, direction: 'right' });

  const leg2 = movePose(move, 8000);
  assert.equal(leg2?.direction, 'down');

  const old = { action: move, startsOnDisplayMs: move.started_at_ms };
  const next = { ...move, action_id: 'redirect', replaces_action_id: move.action_id, started_at_ms: 6000 };
  const turn = prepareDisplayTurn(old, next, 6500);
  assert.ok(turn);
  // Turning backwards from 6500 toward 6000 along a rightward leg faces left.
  assert.equal(displayTurnPose(turn, 6516)?.direction, 'left');
});

test('CampusMotionEngine freezes coordinates and clock immediately on PAUSED, disconnect, and reload', () => {
  const makeRun = (status: RunState['status'], simTimeMs: number, posX: number): RunState => ({
    run_id: 'run-freeze',
    experiment_id: 'exp-1',
    name: 'v3 冻结校验',
    status,
    sim_time_ms: simTimeMs,
    last_seq: 10,
    map_id: 'campus-grid-v1',
    run_epoch: 1,
    sim_speed: 1,
    sampled_at: '2026-11-28T00:00:00Z',
    recovery_reason: null,
    routes: [],
    locations: [{ location_id: 'teaching', name: '教学楼', is_open: true, position: { x: 0, y: 0 } }],
    rule_status: { mode: 'rule', status: 'ok', failed_jobs: 0, message: null },
    agents: [{
      agent_id: 'a1',
      name: '陈宇',
      location_id: null,
      location_name: null,
      position: { x: posX, y: 0 },
      current_goal: 'hall',
      action: move,
      plan_version: 2,
      last_decision: null,
      decision_status: null,
      sprite_key: 'student-1',
    }],
  });

  const engine = new CampusMotionEngine();
  engine.syncSnapshot(makeRun('RUNNING', 6000, 93), true, 1000, 'a1');
  const running1 = engine.step(1200);
  assert.equal(running1.frozen, false);
  assert.equal(running1.poses[0].phase, 'moving');
  assert.equal(running1.poses[0].direction, 'right');
  const movedX = running1.poses[0].x;
  assert.ok(movedX > 93);

  // Disconnect while RUNNING: hold last visible pose & clock completely frozen.
  engine.syncSnapshot(makeRun('RUNNING', 6000, 93), false, 1250, 'a1');
  const offline1 = engine.step(1400);
  const offline2 = engine.step(2800);
  assert.equal(offline1.frozen, true);
  assert.equal(offline1.poses[0].phase, 'disconnected');
  assert.equal(offline1.poses[0].x, movedX);
  assert.equal(offline2.poses[0].x, movedX);
  assert.equal(offline2.displayTimeMs, offline1.displayTimeMs);

  // PAUSED: snap immediately to authoritative server position and never extrapolate.
  engine.syncSnapshot(makeRun('PAUSED', 6800, 200), true, 3000, 'a1');
  const paused1 = engine.step(3000);
  const paused2 = engine.step(6000);
  assert.equal(paused1.frozen, true);
  assert.equal(paused1.poses[0].phase, 'paused');
  assert.equal(paused1.poses[0].x, 200);
  assert.equal(paused2.poses[0].x, 200);
  assert.equal(paused2.displayTimeMs, 6800);
});

test('fresh CampusMotionEngine restores 4-way direction on PAUSED reload while strictly locking authoritative coords', () => {
  const multiLegMove: MoveAction = {
    action_id: 'move-grid-1',
    type: 'MOVE',
    from_location_id: 'dorm-lounge',
    to_location_id: 'cafeteria-counter',
    started_at_ms: 1000,
    ends_at_ms: 10000,
    segments: [
      {
        route_id: 'grid:campus-grid-v1',
        duration_ms: 9000,
        // 3 equal-length orthogonal legs (300px each -> 3000ms each): right -> up -> left
        path: [
          { x: 300, y: 752 },
          { x: 600, y: 752 },
          { x: 600, y: 452 },
          { x: 300, y: 452 },
        ],
      },
    ],
  };

  const cases: Array<{ simTimeMs: number; authX: number; authY: number; expectedDir: 'right' | 'up' | 'left' }> = [
    { simTimeMs: 2500, authX: 448.9, authY: 752, expectedDir: 'right' },
    { simTimeMs: 5500, authX: 600, authY: 601.2, expectedDir: 'up' },
    { simTimeMs: 8500, authX: 451.4, authY: 452, expectedDir: 'left' },
  ];

  for (const tc of cases) {
    // Fresh instance simulates full browser page reload (empty lastDirections).
    const reloadedEngine = new CampusMotionEngine();
    const pausedRun: RunState = {
      run_id: 'run-paused-reload',
      experiment_id: 'exp-v3',
      name: 'v3 暂停刷新朝向校验',
      status: 'PAUSED',
      sim_time_ms: tc.simTimeMs,
      last_seq: 20,
      map_id: 'campus-grid-v1',
      run_epoch: 1,
      sim_speed: 1,
      sampled_at: '2026-11-28T02:00:00Z',
      recovery_reason: null,
      routes: [],
      locations: [],
      rule_status: { mode: 'rule', status: 'ok', failed_jobs: 0, message: null },
      agents: [{
        agent_id: 'agent-walker',
        name: '王悦',
        location_id: null,
        location_name: null,
        position: { x: tc.authX, y: tc.authY },
        current_goal: 'cafeteria-counter',
        action: multiLegMove,
        plan_version: 2,
        last_decision: null,
        decision_status: null,
        sprite_key: 'student-5',
        activity_description: '赶去食堂吃午饭',
      }],
    };

    reloadedEngine.syncSnapshot(pausedRun, true, 1000);
    const first = reloadedEngine.step(1000);
    const later = reloadedEngine.step(5000);

    assert.equal(first.frozen, true);
    assert.equal(later.frozen, true);
    assert.equal(first.poses[0].phase, 'paused');
    assert.equal(first.poses[0].direction, tc.expectedDir);
    assert.equal(later.poses[0].direction, tc.expectedDir);
    // Coordinates MUST stay strictly locked to authoritative server position (zero interpolation overwrite & zero drift).
    assert.equal(first.poses[0].x, tc.authX);
    assert.equal(first.poses[0].y, tc.authY);
    assert.equal(later.poses[0].x, tc.authX);
    assert.equal(later.poses[0].y, tc.authY);
    assert.equal(later.displayTimeMs, tc.simTimeMs);
    assert.equal(first.poses[0].activityDescription, '赶去食堂吃午饭');
  }
});

test('idle furniture requires exact authoritative location and yields to movement and conversation', () => {
  const map = {
    map_id: 'tsinghua-grid-v1', tile_size_px: 32,
    spots: [{ location_id: 'desk', slots: [
      { x: 59, y: 6, kind: 'chair', facing: 'up' }, { x: 60, y: 6 },
    ] }],
  } as MapPublicView;
  const seated = { agent_id: 'a', position: { x: 1904, y: 208 }, location_id: 'desk', action: null };
  const partner = { ...seated, agent_id: 'b', position: { x: 1936, y: 208 } };
  const sample = (agent = seated, status = 'PAUSED', time = 0) => ({
    run_id: 'r', map_id: map.map_id, status, sim_time_ms: time, sim_speed: 1,
    locations: [], agents: [{ ...agent }, partner],
  } as unknown as RunState);
  const engine = new CampusMotionEngine();
  engine.setMap(map);
  for (const invalid of [{ ...seated, location_id: 'other' }, { ...seated, position: { x: 1904.1, y: 208 } }]) {
    engine.syncSnapshot(sample(invalid), true, 0);
    assert.equal(engine.step(0).poses[0].direction, 'down');
  }
  engine.syncSnapshot(sample(), true, 0);
  assert.deepEqual(engine.step(0).poses.map(p => p.direction), ['up', 'down']);
  const chatting = { ...seated, chatting_with: 'b' };
  engine.syncSnapshot(sample(chatting, 'RUNNING'), true, 1);
  assert.equal(engine.step(1).poses[0].direction, 'right');
  engine.syncSnapshot(sample(seated, 'RUNNING'), false, 2);
  engine.setMap(null);
  assert.equal(engine.step(1000).poses[0].direction, 'right');
  engine.syncSnapshot(sample(), true, 1001);
  engine.setMap(map);
  assert.equal(engine.step(1001).poses[0].direction, 'up');

  const action = {
    ...move, started_at_ms: 0, ends_at_ms: 280, to_location_id: 'desk',
    segments: [{ route_id: 'grid', duration_ms: 280, path: [{ x: 1872, y: 208 }, seated.position] }],
  };
  const arriving = sample(seated, 'RUNNING');
  arriving.agents[0].action = action;
  arriving.agents[0].location_id = null;
  engine.syncSnapshot(arriving, true, 1100);
  engine.step(1200);
  engine.syncSnapshot(sample(seated, 'RUNNING', 280), true, 1201);
  const finishing = engine.step(1201).poses[0];
  assert.equal(finishing.moving, true);
  assert.equal(finishing.direction, 'right');
  const arrived = engine.step(1500).poses[0];
  assert.deepEqual([arrived.x, arrived.y, arrived.direction], [1904, 208, 'up']);
});
