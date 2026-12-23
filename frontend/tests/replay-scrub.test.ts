import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { DomainEvent, ReplayMeta, RunState } from '../src/api/simulation.ts';
import { campusStamp, campusTime } from '../src/features/workbench/campus-time.ts';
import { campusMinute, sunlight } from '../src/features/workbench/map/garden-time.ts';
import { ReplayTimelineStore } from '../src/features/workbench/replay/replay-projector.ts';
import {
  clampReplayTimeMs,
  createScrubScheduler,
  shouldRefreshLighting,
} from '../src/features/workbench/replay/scrub-control.ts';

function makeMeta(durationMs: number, totalSeq: number): ReplayMeta {
  const initial: RunState = {
    run_id: 'run-scrub-test',
    experiment_id: 'exp-scrub',
    name: '快速拖动测试运行',
    status: 'FINISHED',
    sim_time_ms: 0,
    last_seq: 0,
    schema_version: 3,
    map_id: 'tsinghua-grid-v1',
    simulation_mode: 'hybrid',
    campus_clock: { start_at: '2026-09-07T08:00', time_multiplier: 60, ms_per_tile: 160 },
    run_epoch: 0,
    sim_speed: 1,
    sampled_at: '2026-12-24T00:00:00Z',
    recovery_reason: null,
    routes: [],
    activities: [],
    rule_status: { mode: 'hybrid', status: 'ok', failed_jobs: 0, message: null },
    locations: [
      { location_id: 'loc-a', name: '旧图书馆', is_open: true, position: { x: 100, y: 100 }, arena_id: 'old-lib', notes: [] },
      { location_id: 'loc-b', name: '荷塘', is_open: true, position: { x: 400, y: 300 }, arena_id: 'pond', notes: [] },
    ],
    agents: [
      {
        agent_id: 'a1',
        name: '林夏',
        location_id: 'loc-a',
        location_name: '旧图书馆',
        position: { x: 100, y: 100 },
        current_goal: null,
        action: null,
        plan_version: 0,
        last_decision: null,
        decision_status: null,
        sprite_key: 'student-1',
        tier: 'core',
        arena_id: 'old-lib',
        emoji: null,
        activity_description: null,
        chatting_with: null,
      },
    ],
  };

  return {
    run_id: initial.run_id,
    experiment_id: initial.experiment_id,
    name: initial.name,
    status: 'FINISHED',
    schema_version: 3,
    map_id: 'tsinghua-grid-v1',
    simulation_mode: 'hybrid',
    duration_ms: durationMs,
    total_seq: totalSeq,
    event_count: totalSeq,
    is_live_running: false,
    snapshot_cursors: [],
    initial_state: initial,
  };
}

function makeEvent(seq: number, type: string, simTimeMs: number, payload: Record<string, any>): DomainEvent {
  return {
    event_id: `evt-${seq}`,
    run_id: 'run-scrub-test',
    seq,
    type,
    schema_version: 1,
    sim_time_ms: simTimeMs,
    occurred_at: '2026-12-24T00:00:00Z',
    correlation_id: 'corr-1',
    causation_id: 'cmd-1',
    payload,
  };
}

test('createScrubScheduler throttles rapid local drags and commits final release value cleanly', () => {
  let clock = 1000;
  let nextTimerId = 1;
  const timers = new Map<number, () => void>();
  const previews: number[] = [];
  const commits: number[] = [];

  const scheduler = createScrubScheduler({
    throttleMs: 100,
    now: () => clock,
    setTimer: (fn) => {
      const id = nextTimerId++;
      timers.set(id, fn);
      return id as unknown as ReturnType<typeof setTimeout>;
    },
    clearTimer: (handle) => {
      timers.delete(handle as unknown as number);
    },
    canPreviewLocally: () => true,
    onPreview: (ms) => previews.push(ms),
    onCommit: (ms) => commits.push(ms),
  });

  // Simulate 50 rapid drag ticks within 50ms (1ms apart)
  for (let i = 0; i < 50; i += 1) {
    clock += 1;
    scheduler.scrub(i * 1000);
  }
  assert.equal(scheduler.isScrubbing(), true);
  // Only the leading tick should have fired so far (1 instead of 50)
  assert.deepEqual(previews, [0]);
  assert.equal(timers.size, 1);

  // Advance clock past throttle window and flush trailing timer -> previews latest position (49000)
  clock += 100;
  const trailing = [...timers.values()][0];
  timers.clear();
  trailing();
  assert.deepEqual(previews, [0, 49_000]);

  // Rapid drag again, then release immediately -> commit cancels trailing timer and emits exact final value
  clock += 10;
  scheduler.scrub(12_000);
  clock += 10;
  scheduler.scrub(88_000);
  assert.equal(timers.size, 1);

  scheduler.commit(88_000);
  assert.equal(scheduler.isScrubbing(), false);
  assert.equal(timers.size, 0);
  assert.deepEqual(commits, [88_000]);
});

test('createScrubScheduler suppresses remote/uncovered previews while dragging and commits once on release', () => {
  const previews: number[] = [];
  const commits: number[] = [];
  const scheduler = createScrubScheduler({
    throttleMs: 100,
    canPreviewLocally: (ms) => ms <= 5_000,
    onPreview: (ms) => previews.push(ms),
    onCommit: (ms) => commits.push(ms),
  });

  for (const pos of [20_000, 45_000, 120_000, 90_000, 180_000]) {
    scheduler.scrub(pos);
  }
  assert.deepEqual(previews, []);
  assert.deepEqual(commits, []);

  scheduler.commit(180_000);
  assert.deepEqual(commits, [180_000]);
  assert.equal(scheduler.isScrubbing(), false);
});

test('clampReplayTimeMs and campus/garden time helpers never throw on NaN or non-finite inputs', () => {
  assert.equal(clampReplayTimeMs(Number.NaN, 100_000), 0);
  assert.equal(clampReplayTimeMs(-500, 100_000), 0);
  assert.equal(clampReplayTimeMs(999_999, 100_000), 100_000);
  assert.equal(clampReplayTimeMs(42_500.9, 100_000), 42_500);

  const clock = { start_at: '2026-09-07T08:00', time_multiplier: 60, ms_per_tile: 160 };
  assert.equal(campusTime(clock, Number.NaN), '2026-09-07T08:00');
  assert.ok(campusStamp(clock, Number.POSITIVE_INFINITY).startsWith('2026-09-07'));
  assert.equal(campusMinute(clock, Number.NaN), 720);
  const sun = sunlight(Number.NaN);
  assert.equal(sun.stage, '正午');
  assert.ok(Number.isFinite(sun.alpha));
});

test('shouldRefreshLighting throttles GPU texture uploads during rapid scrubbing and allows final settle', () => {
  assert.equal(
    shouldRefreshLighting({
      signature: 'sig-1',
      previousSignature: '',
      nowMs: 100,
      lastRefreshNowMs: Number.NEGATIVE_INFINITY,
    }),
    true,
  );
  // Rapid drag 30ms later -> throttled
  assert.equal(
    shouldRefreshLighting({
      signature: 'sig-2',
      previousSignature: 'sig-1',
      nowMs: 130,
      lastRefreshNowMs: 100,
      minIntervalMs: 120,
    }),
    false,
  );
  // Same signature -> never refreshes
  assert.equal(
    shouldRefreshLighting({
      signature: 'sig-1',
      previousSignature: 'sig-1',
      nowMs: 500,
      lastRefreshNowMs: 100,
      minIntervalMs: 120,
    }),
    false,
  );
  // After interval passes -> refreshes final settled frame
  assert.equal(
    shouldRefreshLighting({
      signature: 'sig-2',
      previousSignature: 'sig-1',
      nowMs: 220,
      lastRefreshNowMs: 100,
      minIntervalMs: 120,
    }),
    true,
  );
});

test('ReplayTimelineStore canvas projection caps dialogue slices and preserves anti-spoiler backward scrubbing', () => {
  const events: DomainEvent[] = [];
  for (let i = 1; i <= 1_200; i += 1) {
    const t = i * 500;
    if (i % 10 === 0) {
      events.push(
        makeEvent(i, 'MessageDelivered', t, {
          from_agent_id: 'a1',
          to_agent_id: 'a2',
          message: `对话消息 #${i}`,
          conversation_id: `conv-${i}`,
        }),
      );
    } else if (i % 25 === 0) {
      events.push(
        makeEvent(i, 'AgentArrived', t, {
          agent_id: 'a1',
          location_id: i % 50 === 0 ? 'loc-b' : 'loc-a',
        }),
      );
    } else {
      events.push(makeEvent(i, 'AgentObserved', t, { agent_id: 'a1', observed_agent_ids: [] }));
    }
  }

  const store = new ReplayTimelineStore(makeMeta(events.at(-1)!.sim_time_ms, events.length), {
    keyframeStride: 100,
  });
  store.appendEvents(events);

  // cursorAtTime gives exact seq without copying
  assert.deepEqual(store.cursorAtTime(250_000), { timeMs: 250_000, seq: 500, eventCount: 500 });

  // Canvas projection at end returns <= 80 dialogue events (out of 120 total dialogue / 1200 total events)
  const canvasEnd = store.projectCanvasFrameAtTime(600_000, 80);
  const fullEnd = store.projectAtTime(600_000);
  assert.equal(canvasEnd.seq, 1_200);
  assert.equal(canvasEnd.visibleEvents.length, 80);
  assert.equal(fullEnd.visibleEvents.length, 1_200);
  assert.equal(canvasEnd.run.agents[0].location_id, fullEnd.run.agents[0].location_id);

  // Repeated canvas call at same seq reuses exact dialogue slice reference
  const canvasEndAgain = store.projectCanvasFrameAtTime(600_000, 80);
  assert.equal(canvasEndAgain.visibleEvents, canvasEnd.visibleEvents);

  // Rapid forward & backward scrub preserves identical state and never leaks future dialogues
  for (const probeMs of [590_000, 12_500, 410_000, 5_000, 305_000, 0, 500_000, 25_000]) {
    const canvasFrame = store.projectCanvasFrameAtTime(probeMs, 80);
    const fullFrame = store.projectAtTime(probeMs);
    assert.equal(canvasFrame.seq, fullFrame.seq);
    assert.equal(canvasFrame.run.agents[0].location_id, fullFrame.run.agents[0].location_id);
    for (const ev of canvasFrame.visibleEvents) {
      assert.ok(ev.seq <= canvasFrame.seq, `dialogue seq ${ev.seq} must not exceed cursor ${canvasFrame.seq}`);
      assert.ok(ev.sim_time_ms <= probeMs);
    }
  }
});
