import { campusTime, simulationTime, retimeActivity } from '../src/features/workbench/campus-time.ts';
import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { DomainEvent, ReplayMeta, RunState } from '../src/api/simulation.ts';
import type { MapPublicView } from '../src/api/maps.ts';
import { CampusMotionEngine } from '../src/features/workbench/map/motion-engine.ts';
import type { ReplayDrive } from '../src/features/workbench/map/types.ts';
import {
  createDefaultReplayProjector,
  ReplayTimelineStore,
} from '../src/features/workbench/replay/replay-projector.ts';

function makeInitialRun(schemaVersion = 3): RunState {
  return {
    run_id: 'run-replay-1',
    experiment_id: 'exp-1',
    name: '回放测试运行',
    status: schemaVersion === 1 ? 'RUNNING' : 'DRAFT',
    sim_time_ms: 0,
    last_seq: 0,
    schema_version: schemaVersion,
    map_id: schemaVersion === 3 ? 'campus-grid-v1' : null,
    simulation_mode: schemaVersion === 3 ? 'hybrid' : 'rule',
    run_epoch: 0,
    sim_speed: 1,
    sampled_at: '2026-12-14T00:00:00Z',
    recovery_reason: null,
    routes: [],
    activities: [],
    rule_status: { mode: 'hybrid', status: 'ok', failed_jobs: 0, message: null },
    locations: [
      { location_id: 'loc-a', name: '图书馆', is_open: true, position: { x: 100, y: 100 }, arena_id: 'library', notes: [] },
      { location_id: 'loc-b', name: '中心广场', is_open: true, position: { x: 300, y: 100 }, arena_id: 'plaza', notes: [] },
    ],
    agents: [
      {
        agent_id: 'a1',
        name: '林夏',
        location_id: 'loc-a',
        location_name: '图书馆',
        position: { x: 100, y: 100 },
        current_goal: null,
        action: null,
        plan_version: 0,
        last_decision: null,
        decision_status: null,
        sprite_key: 'student-1',
        tier: 'core',
        arena_id: 'library',
        emoji: null,
        activity_description: null,
        chatting_with: null,
      },
      {
        agent_id: 'a2',
        name: '陈宇',
        location_id: 'loc-a',
        location_name: '图书馆',
        position: { x: 132, y: 100 },
        current_goal: null,
        action: null,
        plan_version: 0,
        last_decision: null,
        decision_status: null,
        sprite_key: 'student-2',
        tier: 'core',
        arena_id: 'library',
        emoji: null,
        activity_description: null,
        chatting_with: null,
      },
    ],
  };
}

function makeEvent(seq: number, type: string, simTimeMs: number, payload: Record<string, any>): DomainEvent {
  return {
    event_id: `evt-${seq}`,
    run_id: 'run-replay-1',
    seq,
    type,
    schema_version: 1,
    sim_time_ms: simTimeMs,
    occurred_at: '2026-12-14T00:00:00Z',
    correlation_id: 'corr-1',
    causation_id: 'cmd-1',
    payload,
  };
}

function makeMeta(durationMs: number, totalSeq: number, schemaVersion = 3): ReplayMeta {
  return {
    run_id: 'run-replay-1',
    experiment_id: 'exp-1',
    name: '回放测试运行',
    status: 'FINISHED',
    schema_version: schemaVersion,
    map_id: schemaVersion === 3 ? 'campus-grid-v1' : null,
    simulation_mode: schemaVersion === 3 ? 'hybrid' : 'rule',
    duration_ms: durationMs,
    total_seq: totalSeq,
    event_count: totalSeq,
    is_live_running: false,
    snapshot_cursors: [],
    initial_state: makeInitialRun(schemaVersion),
  };
}

test('Stage 6 replays server beds, continued MOVE and immediate slot arrival across keyframes', () => {
  const meta = makeMeta(20000, 6);
  meta.map_id = meta.initial_state.map_id = 'tsinghua-grid-v1';
  const [a, b] = meta.initial_state.agents;
  const bed = { location_id: 'dorm-303-beds', location_name: '303宿舍床位', arena_id: 'dorm-undergrad-303' };
  Object.assign(a, bed, { position: { x: 2384, y: 144 }, current_goal: 'xuetang-desks' });
  Object.assign(b, bed, { position: { x: 2448, y: 144 } });
  meta.initial_state.locations = [
    { ...bed, name: bed.location_name, position: a.position, is_open: true, notes: [] },
    { location_id: 'bridge', name: '石桥', arena_id: 'pond', position: { x: 688, y: 944 }, is_open: true, notes: [] },
  ];
  const decision = { agent_id: 'a1', action: 'MOVE', target: 'bridge', source: 'model' };
  const events = [
    makeEvent(1, 'DecisionRecorded', 0, { ...decision, target: 'tea' }),
    makeEvent(2, 'ActionStarted', 0, {
      agent_id: 'a1', action_id: 'walk', type: 'MOVE', from_location_id: bed.location_id,
      to_location_id: 'tea', started_at_ms: 0, ends_at_ms: 20000,
      segments: [{ route_id: 'walk', duration_ms: 20000, path: [a.position, { x: 400, y: 1500 }] }],
    }),
    makeEvent(3, 'DecisionRecorded', 100, { ...decision, target: 'tea' }),
    makeEvent(4, 'DecisionRecorded', 16520, decision),
    makeEvent(5, 'ActionInterrupted', 16520, {
      agent_id: 'a1', action_id: 'walk', reason: 'redirected',
      position: { x: 752, y: 944, tile_x: 23, tile_y: 29, arena_id: 'pond' },
    }),
    makeEvent(6, 'AgentArrived', 16520, { agent_id: 'a1', action_id: 'instant', location_id: 'bridge' }),
  ];
  for (const stride of [2, 250]) {
    const store = new ReplayTimelineStore(meta, { keyframeStride: stride });
    store.appendEvents(events);
    assert.deepEqual(store.projectAtSeq(0).run.agents, meta.initial_state.agents);
    const moving = store.projectAtSeq(3).run.agents[0];
    assert.equal(moving.plan_version, 1);
    assert.equal(moving.action?.action_id, 'walk');
    assert.equal(moving.current_goal, 'tea');
    const arrived = store.projectAtSeq(6).run.agents[0];
    assert.equal(arrived.location_id, 'bridge');
    assert.equal(arrived.location_name, '石桥');
    assert.equal(arrived.arena_id, 'pond');
    assert.deepEqual(arrived.position, { x: 752, y: 944 });
    assert.equal(arrived.plan_version, 2);
    assert.equal(arrived.action, null);
    assert.equal(arrived.current_goal, 'xuetang-desks');
  }
});

test('projects MOVE interpolation, TALK lock, WAIT location_note, and unknown future events safely', () => {
  const events: DomainEvent[] = [
    makeEvent(1, 'RunStarted', 0, { status: 'RUNNING', run_epoch: 0 }),
    makeEvent(2, 'ActionStarted', 1000, {
      agent_id: 'a1',
      action_id: 'act-wait',
      type: 'WAIT',
      location_id: 'loc-a',
      arena_id: 'library',
      description: '整理读书会笔记',
      emoji: '📚',
      location_note: '读书会改在阅览大厅',
      started_at_ms: 1000,
      ends_at_ms: 3000,
    }),
    makeEvent(3, 'ActionCompleted', 3000, { agent_id: 'a1', action_id: 'act-wait', type: 'WAIT' }),
    makeEvent(4, 'ActionStarted', 3500, {
      agent_id: 'a1',
      action_id: 'act-talk',
      type: 'TALK',
      target_agent_id: 'a2',
      conversation_id: 'conv-1',
      turn: 1,
      end_conversation: true,
      description: '我们一起去广场吧',
      emoji: '💬',
      started_at_ms: 3500,
      ends_at_ms: 5500,
    }),
    makeEvent(5, 'ActionCompleted', 5500, {
      agent_id: 'a1',
      action_id: 'act-talk',
      type: 'TALK',
      conversation_id: 'conv-1',
      partner_agent_id: 'a2',
      conversation_ended: true,
    }),
    makeEvent(6, 'ActionStarted', 6000, {
      agent_id: 'a1',
      action_id: 'act-move',
      type: 'MOVE',
      from_location_id: 'loc-a',
      to_location_id: 'loc-b',
      segments: [{ route_id: 'grid:campus-grid-v1', duration_ms: 4000, path: [{ x: 100, y: 100 }, { x: 300, y: 100 }] }],
      started_at_ms: 6000,
      ends_at_ms: 10000,
    }),
    makeEvent(7, 'FutureObjectPlaced', 7000, { object_id: 'clue-1' }),
    makeEvent(8, 'AgentArrived', 10000, { agent_id: 'a1', action_id: 'act-move', location_id: 'loc-b' }),
    makeEvent(9, 'RunStopped', 11000, { status: 'FINISHED', run_epoch: 1 }),
  ];

  const store = new ReplayTimelineStore(makeMeta(11000, events.length));
  store.appendEvents(events);

  // At t=2000: WAIT active + location_note visible
  const atWait = store.projectAtTime(2000);
  assert.equal(atWait.seq, 2);
  assert.equal(atWait.run.agents[0].emoji, '📚');
  assert.equal(atWait.run.agents[0].activity_description, '整理读书会笔记');
  assert.equal(atWait.run.locations[0].notes?.length, 1);
  assert.equal(atWait.run.locations[0].notes?.[0].text, '读书会改在阅览大厅');

  // At t=4500: both agents chatting_with each other
  const atTalk = store.projectAtTime(4500);
  assert.equal(atTalk.run.agents[0].chatting_with, 'a2');
  assert.equal(atTalk.run.agents[1].chatting_with, 'a1');

  // At t=8000: halfway along MOVE (x=200), unknown event #7 passed through cleanly
  const atMidMove = store.projectAtTime(8000);
  assert.equal(atMidMove.seq, 7);
  assert.equal(atMidMove.run.agents[0].chatting_with, null);
  assert.equal(atMidMove.run.agents[0].position?.x, 200);
  assert.equal(atMidMove.run.agents[0].position?.y, 100);

  // At t=11000: arrived & FINISHED
  const atEnd = store.projectAtTime(11000);
  assert.equal(atEnd.run.status, 'FINISHED');
  assert.equal(atEnd.run.agents[0].location_id, 'loc-b');
  assert.equal(atEnd.run.agents[0].action, null);
});

test('keyframe scrubbing forward and backward matches full linear fold identically', () => {
  const events: DomainEvent[] = [makeEvent(1, 'RunStarted', 0, { status: 'RUNNING', run_epoch: 0 })];
  for (let i = 2; i <= 60; i += 1) {
    const toLoc = i % 2 === 0 ? 'loc-b' : 'loc-a';
    const fromLoc = i % 2 === 0 ? 'loc-a' : 'loc-b';
    const startT = (i - 1) * 1000;
    events.push(
      makeEvent(events.length + 1, 'ActionStarted', startT, {
        agent_id: 'a1',
        action_id: `mv-${i}`,
        type: 'MOVE',
        from_location_id: fromLoc,
        to_location_id: toLoc,
        segments: [{
          route_id: 'grid',
          duration_ms: 800,
          path: fromLoc === 'loc-a' ? [{ x: 100, y: 100 }, { x: 300, y: 100 }] : [{ x: 300, y: 100 }, { x: 100, y: 100 }],
        }],
        started_at_ms: startT,
        ends_at_ms: startT + 800,
      }),
      makeEvent(events.length + 2, 'AgentArrived', startT + 800, {
        agent_id: 'a1',
        action_id: `mv-${i}`,
        location_id: toLoc,
      }),
    );
  }
  const durationMs = events[events.length - 1].sim_time_ms;
  const meta = makeMeta(durationMs, events.length);
  const keyframed = new ReplayTimelineStore(meta, { keyframeStride: 10 });
  const linear = new ReplayTimelineStore(meta, { keyframeStride: 10_000 });
  keyframed.appendEvents(events);
  linear.appendEvents(events);
  assert.ok(keyframed.keyframeCount >= 10);

  // Scrub forward, backward, and mid-walk repeatedly
  for (const probeMs of [55_400, 12_400, 40_800, 1_400, 0, durationMs, 27_400]) {
    const a = keyframed.projectAtTime(probeMs);
    const b = linear.projectAtTime(probeMs);
    assert.equal(a.seq, b.seq);
    assert.deepEqual(a.run.agents[0].position, b.run.agents[0].position);
    assert.equal(a.run.agents[0].location_id, b.run.agents[0].location_id);
  }
});

test('custom projector registration extends ReplayTimelineStore without modifying core engine', () => {
  const projector = createDefaultReplayProjector();
  projector.register('ObjectPickedUp', (state, ev) => {
    const agent = state.agents.get(String(ev.payload.agent_id));
    if (agent) agent.agent.emoji = '🔑';
  });
  const store = new ReplayTimelineStore(makeMeta(5000, 1), { projector });
  store.appendEvents([makeEvent(1, 'ObjectPickedUp', 2000, { agent_id: 'a1' })]);
  assert.equal(store.projectAtTime(2000).run.agents[0].emoji, '🔑');
});

test('CampusMotionEngine replay mode interpolates deterministically across speeds and freezes cleanly on pause', () => {
  const events: DomainEvent[] = [
    makeEvent(1, 'RunStarted', 0, { status: 'RUNNING', run_epoch: 0 }),
    makeEvent(2, 'ActionStarted', 0, {
      agent_id: 'a1',
      action_id: 'mv-1',
      type: 'MOVE',
      from_location_id: 'loc-a',
      to_location_id: 'loc-b',
      segments: [{ route_id: 'grid', duration_ms: 4000, path: [{ x: 100, y: 100 }, { x: 300, y: 100 }] }],
      started_at_ms: 0,
      ends_at_ms: 4000,
    }),
    makeEvent(3, 'AgentArrived', 4000, { agent_id: 'a1', action_id: 'mv-1', location_id: 'loc-b' }),
  ];
  const store = new ReplayTimelineStore(makeMeta(4000, 3));
  store.appendEvents(events);

  const engine = new CampusMotionEngine();
  engine.syncSnapshot(store.meta.initial_state, true, 0);

  let lastTick = { timeMs: 0, seq: 0, ended: false };
  const makeDrive = (playing: boolean, speed: number, targetTimeMs: number, seekVersion: number): ReplayDrive => ({
    playing,
    speed,
    durationMs: 4000,
    targetTimeMs,
    seekVersion,
    projectAt: (ms) => {
      const f = store.projectAtTime(ms);
      return { run: f.run, events: f.visibleEvents, timeMs: f.timeMs, seq: f.seq };
    },
    onTick: (timeMs, seq, ended) => {
      lastTick = { timeMs, seq, ended };
    },
  });

  // Start playing at 4x from t=0: 50ms wall time -> 200ms sim time
  const s0 = engine.step(1000, undefined, undefined, makeDrive(true, 4, 0, 1));
  assert.equal(s0.displayTimeMs, 0);
  assert.equal(s0.animTimeScale, 3); // clamped max 3x walk frame rate

  const s1 = engine.step(1050, undefined, undefined, makeDrive(true, 4, 0, 1));
  assert.equal(s1.displayTimeMs, 200);
  assert.equal(s1.poses[0].x, 110);
  assert.equal(s1.poses[0].direction, 'right');
  assert.equal(s1.poses[0].phase, 'moving');

  // Pause mid-walk: advancing wall clock does NOT move sprite or clock
  const sPaused = engine.step(1500, undefined, undefined, makeDrive(false, 4, 0, 1));
  assert.equal(sPaused.frozen, true);
  assert.equal(sPaused.displayTimeMs, 200);
  assert.equal(sPaused.poses[0].x, 110);
  assert.equal(sPaused.poses[0].phase, 'paused');

  // Seek directly to t=2000 (halfway)
  const sSeek = engine.step(1600, undefined, undefined, makeDrive(false, 1, 2000, 2));
  assert.equal(sSeek.displayTimeMs, 2000);
  assert.equal(sSeek.poses[0].x, 200);
  assert.equal(sSeek.poses[0].direction, 'right');

  // Resume to end -> triggers ended=true cleanly
  const sEnd = engine.step(1650, undefined, undefined, makeDrive(true, 8, 3900, 3));
  assert.equal(sEnd.displayTimeMs, 3900);
  const sDone = engine.step(1700, undefined, undefined, makeDrive(true, 8, 3900, 3));
  assert.equal(sDone.displayTimeMs, 4000);
  assert.equal(lastTick.ended, true);
  engine.setMap({
    map_id: 'campus-grid-v1', tile_size_px: 8,
    spots: [{ location_id: 'loc-b', slots: [{ x: 37, y: 12, kind: 'chair', facing: 'up' }] }],
  } as MapPublicView);
  for (const seek of [4, 6]) {
    const paused = engine.step(1800, undefined, undefined, makeDrive(false, 1, 4000, seek));
    assert.deepEqual([paused.poses[0].x, paused.poses[0].y, paused.poses[0].direction], [300, 100, 'up']);
    const midway = engine.step(1900, undefined, undefined, makeDrive(false, 1, 2000, seek + 1));
    assert.equal(midway.poses[0].direction, 'right');
  }
});

test('preserves authoritative location_note_id across instant/timed WAIT without duplication and falls back for legacy notes', () => {
  const events: DomainEvent[] = [
    makeEvent(1, 'RunStarted', 0, { status: 'RUNNING', run_epoch: 0 }),
    // Instant WAIT (duration_ms=None): note emitted only on DecisionRecorded
    makeEvent(2, 'DecisionRecorded', 1000, {
      agent_id: 'a1',
      source: 'model',
      action: 'WAIT',
      target: null,
      summary: '留即时便签',
      memory_refs: [],
      location_note: '即时便签文本',
      location_note_id: 'note-auth-1',
      location_note_location_id: 'loc-a',
    }),
    // Timed WAIT: DecisionRecorded + ActionStarted share the same authoritative location_note_id
    makeEvent(3, 'DecisionRecorded', 2000, {
      agent_id: 'a1',
      source: 'model',
      action: 'WAIT',
      target: null,
      summary: '留定时便签',
      memory_refs: [],
      location_note: '定时便签文本',
      location_note_id: 'note-auth-2',
      location_note_location_id: 'loc-a',
    }),
    makeEvent(4, 'ActionStarted', 2000, {
      agent_id: 'a1',
      action_id: 'act-wait-2',
      type: 'WAIT',
      location_id: 'loc-a',
      description: '定时停留',
      location_note: '定时便签文本',
      location_note_id: 'note-auth-2',
      started_at_ms: 2000,
      ends_at_ms: 5000,
    }),
    // Legacy ActionStarted without location_note_id still falls back to replay-note-<event_id>
    makeEvent(5, 'ActionStarted', 6000, {
      agent_id: 'a1',
      action_id: 'act-wait-legacy',
      type: 'WAIT',
      location_id: 'loc-a',
      description: '旧版便签',
      location_note: '旧版便签文本',
      started_at_ms: 6000,
      ends_at_ms: 8000,
    }),
  ];

  const store = new ReplayTimelineStore(makeMeta(8000, events.length));
  store.appendEvents(events);
  const finalFrame = store.projectAtTime(8000);
  const notes = finalFrame.run.locations[0].notes ?? [];
  assert.deepEqual(
    notes.map((n) => ({ id: n.note_id, text: n.text })),
    [
      { id: 'note-auth-1', text: '即时便签文本' },
      { id: 'note-auth-2', text: '定时便签文本' },
      { id: 'replay-note-evt-5', text: '旧版便签文本' },
    ],
  );
});

test('projectAtSeq distinguishes multiple events sharing the exact same sim_time_ms', () => {
  const events: DomainEvent[] = [
    makeEvent(1, 'RunStarted', 0, { status: 'RUNNING', run_epoch: 0 }),
    makeEvent(2, 'DecisionRecorded', 5000, {
      agent_id: 'a1',
      source: 'model',
      action: 'TALK',
      target: 'a2',
      summary: '准备搭话',
      memory_refs: [],
    }),
    makeEvent(3, 'ActionStarted', 5000, {
      agent_id: 'a1',
      action_id: 'talk-1',
      type: 'TALK',
      target_agent_id: 'a2',
      conversation_id: 'conv-same-ms',
      turn: 1,
      end_conversation: false,
      description: '你好呀！',
      emoji: '💬',
      started_at_ms: 5000,
      ends_at_ms: 9000,
    }),
    makeEvent(4, 'MessageDelivered', 5000, {
      conversation_id: 'conv-same-ms',
      turn: 1,
      from_agent_id: 'a1',
      to_agent_id: 'a2',
      message: '你好呀！',
      end_conversation: false,
      emoji: '💬',
    }),
  ];

  const store = new ReplayTimelineStore(makeMeta(10000, events.length));
  store.appendEvents(events);

  const atSeq2 = store.projectAtSeq(2, 5000);
  assert.equal(atSeq2.seq, 2);
  assert.equal(atSeq2.visibleEvents.length, 2);
  assert.equal(atSeq2.visibleEvents.at(-1)?.seq, 2);
  assert.equal(atSeq2.run.agents[0].chatting_with, null);

  const atSeq3 = store.projectAtSeq(3, 5000);
  assert.equal(atSeq3.seq, 3);
  assert.equal(atSeq3.visibleEvents.length, 3);
  assert.equal(atSeq3.run.agents[0].chatting_with, 'a2');
  assert.equal(atSeq3.run.agents[0].emoji, '💬');
  assert.equal(atSeq3.run.agents[0].activity_description, null);

  // Historical TALK with prose stuffed into emoji degrades safely to '💬' and keeps activity_description null
  const legacyProseStore = new ReplayTimelineStore(makeMeta(10000, 1));
  legacyProseStore.appendEvents([
    makeEvent(1, 'ActionStarted', 5000, {
      agent_id: 'a1',
      action_id: 'talk-prose',
      type: 'TALK',
      target_agent_id: 'a2',
      conversation_id: 'conv-prose',
      turn: 1,
      end_conversation: false,
      description: '晚上见！',
      emoji: '好的晚上七点见',
      started_at_ms: 5000,
      ends_at_ms: 9000,
    }),
  ]);
  const projectedProse = legacyProseStore.projectAtSeq(1, 5000).run.agents[0];
  assert.equal(projectedProse.emoji, '💬');
  assert.equal(projectedProse.activity_description, null);

  const atSeq4 = store.projectAtSeq(4, 5000);
  assert.equal(atSeq4.seq, 4);
  assert.equal(atSeq4.visibleEvents.length, 4);
  assert.equal(atSeq4.visibleEvents.at(-1)?.type, 'MessageDelivered');
});

test('Stage 7 clock arithmetic and preset activities are timezone independent', () => {
  const base = { start_at: '2028-02-28T23:59', time_multiplier: 77, ms_per_tile: 160 };
  assert.equal(simulationTime(base, '2028-02-29T00:00'), 780);
  assert.equal(campusTime(base, 780), '2028-02-29T00:00');
  const activity = { activity_id: 'tsinghua-lecture', location_id: 'loc-a', name: '讲座',
    starts_at_ms: 180000, ends_at_ms: 270000 };
  const prev = { ...base, start_at: '2026-09-07T06:00', time_multiplier: 60 };
  const changed = retimeActivity(activity, prev, base);
  assert.equal(campusTime(base, changed.starts_at_ms), '2028-02-29T09:00');
  assert.equal(campusTime(base, changed.ends_at_ms), '2028-02-29T10:30');
});

test('Stage 7 calendar sleep and schedule deltas survive keyframe seeks at identical timestamps', () => {
  const meta = makeMeta(120000, 5);
  meta.initial_state.campus_clock = { start_at: '2026-09-07T23:00', time_multiplier: 60, ms_per_tile: 160 };
  meta.initial_state.replay_schedules = { a1: [], a2: [] };
  const item = { target_location_id: 'loc-b', schedule_id: 's1', at_sim_time_ms: 30000, source: 'plan' };
  const decision = { agent_id: 'a1', action: 'WAIT', source: 'model', summary: '睡觉', plan_version: 1 };
  const events = [
    makeEvent(1, 'DecisionRecorded', 0, { ...decision, schedule_delta: { upsert: [item], remove: [] } }),
    makeEvent(2, 'ActionStarted', 0, { agent_id: 'a1', action_id: 'sleep', activity_kind: 'sleep',
      type: 'WAIT', started_at_ms: 0, ends_at_ms: 60000 }),
    makeEvent(3, 'ActionCompleted', 60000, { agent_id: 'a1', action_id: 'sleep', type: 'WAIT' }),
    makeEvent(4, 'DecisionRecorded', 60000, { ...decision, summary: '吃饭', plan_version: 2, schedule_delta: { remove: ['s1'] } }),
    makeEvent(5, 'ActionStarted', 60000, { agent_id: 'a1', action_id: 'meal', type: 'WAIT', activity_kind: 'meal' }),
  ];
  for (const stride of [2, 250]) {
    const store = new ReplayTimelineStore(meta, { keyframeStride: stride });
    store.appendEvents(events);
    const late = store.projectAtSeq(5).run;
    assert.equal(late.campus_time, '2026-09-08T00:00');
    assert.equal(late.agents[0].is_sleeping, false);
    assert.equal(late.agents[0].activity_kind, 'meal');
    assert.equal(late.agents[0].current_goal, null);
    assert.equal(store.projectAtSeq(3).run.replay_schedules?.a1.length, 1);
    const early = store.projectAtSeq(2).run.agents[0];
    assert.equal(early.expected_wake_at_sim_time_ms, 60000);
    assert.equal(early.is_sleeping, true);
    assert.equal(early.decision_status?.summary, '睡觉');
    assert.equal(late.agents[0].decision_status?.summary, '吃饭');
    assert.equal(early.current_goal, 'loc-b');
  }
});

test('Stage 8 object snapshots survive backwards seeking and never alter earlier frames', () => {
  const initial = { object_id: 'o1', name: '<img src=x>', description: '失物', version: 1, portable: true,
    tile_x: 2, tile_y: 3, arena_id: 'library', holder_id: null, hidden: false, visibility: 'room' };
  const store = new ReplayTimelineStore(makeMeta(5000, 5), { keyframeStride: 2 });
  store.appendEvents([
    makeEvent(1, 'ObjectPlaced', 1000, initial),
    makeEvent(2, 'ObjectObserved', 2000, { ...initial, agent_id: 'a1' }),
    makeEvent(3, 'ObjectMoved', 3000, { ...initial, version: 2, tile_x: null, tile_y: null,
      holder_id: 'a1', arena_id: null, action: 'PICK_UP', agent_id: 'a1' }),
    makeEvent(4, 'ObjectMoved', 4000, { ...initial, version: 3, hidden: true, action: 'PLACE', agent_id: 'a1' }),
    makeEvent(5, 'ObjectRemoved', 5000, { ...initial, version: 3 }),
  ]);
  assert.deepEqual(store.projectAtSeq(5).run.world_objects, []);
  assert.equal(store.projectAtSeq(3).run.world_objects?.[0].holder_id, 'a1');
  assert.equal(store.projectAtSeq(4).run.world_objects?.[0].hidden, true);
  assert.deepEqual(store.projectAtSeq(2).run.world_objects, [initial]);
  assert.deepEqual(store.projectAtSeq(0).run.world_objects, []);
});

test('public speech is visible only at the intersection of time and seq across keyframes', async () => {
  const { extractSpeechBubbles, indexDialogueEvents } = await import('../src/features/workbench/map/bubble-state.ts');
  const meta = makeMeta(15000, 6);
  const activity_id = 'custom';
  meta.initial_state.activities = [{
    name: '讨论', location_id: 'loc-a', activity_id, host_agent_id: 'a1',
    starts_at_ms: 100, ends_at_ms: 12000, activity_type: 'hosted', speech_count: 0,
  }];
  const join = { type: 'JOIN_ACTIVITY', activity_id, ends_at_ms: 12000 };
  const speech = { speaker_agent_id: 'a1', recipient_agent_ids: ['a1', 'a2'], activity_id, message: '青梧47' };
  const events = [
    makeEvent(1, 'DecisionRecorded', 100, { action: 'JOIN_ACTIVITY', agent_id: 'a1' }),
    makeEvent(2, 'ActionStarted', 100, { ...join, agent_id: 'a1', action_id: 'host', activity_role: 'host',
      participant_count: 1, activity_state: { first_started_at_ms: 100, speech_count: 1 }, public_speech: speech }),
    makeEvent(3, 'ActionStarted', 100, { ...join, agent_id: 'a2', action_id: 'listener', participant_count: 2, activity_role: 'participant' }),
    makeEvent(4, 'DecisionRecorded', 500, { agent_id: 'a1', activity_id, public_speech: { ...speech, message: '松影26' },
      activity_state: { first_started_at_ms: 100, speech_count: 2 }, continue_current: 'host', plan_version: 1 }),
    makeEvent(5, 'ActionInterrupted', 900, { agent_id: 'a1', action_id: 'host', reason: 'action_replaced' }),
    makeEvent(6, 'ActionInterrupted', 900, { agent_id: 'a2', action_id: 'listener', reason: 'host_left', plan_version: 2 }),
  ];
  const store = new ReplayTimelineStore(meta, { keyframeStride: 2 });
  store.appendEvents(events);
  const at = (seq: number, time: number) => store.projectAtSeq(seq, time).run.activities![0];
  assert.equal(at(1, 100).status, 'waiting_host');
  assert.equal(at(2, 100).speech_count, 1);
  assert.deepEqual(at(3, 100).listener_agent_ids, ['a2']);
  assert.equal(at(4, 499).speech_count, 1);
  assert.equal(at(4, 500).speech_count, 2);
  assert.equal(at(6, 900).status, 'interrupted');
  assert.equal(at(6, 900).participant_count, 2);
  assert.equal(at(6, 12000).status, 'ended');
  assert.equal(at(4, 99).status, 'not_started');
  const indexed = indexDialogueEvents(events);
  const bubbles = (ms: number) => extractSpeechBubbles(indexed, meta.initial_state.agents, ms);
  assert.equal(bubbles(99).length, 0);
  assert.equal(bubbles(499)[0].text, '青梧47');
  assert.equal(bubbles(500)[0].text, '松影26');
  assert.equal(bubbles(10499)[0].speakerName.startsWith('【公开】'), true);
  assert.equal(bubbles(10500).length, 0);
});

test('retiming a saved cross-day event preserves both absolute dates without a preset ID', () => {
  const old = { start_at: '2026-09-07T06:00', time_multiplier: 60, ms_per_tile: 160 };
  const next = { ...old, start_at: '2026-09-07T08:00', time_multiplier: 77 };
  const retimed = retimeActivity({ activity_id: 'user-1', name: '夜谈', location_id: 'a',
    starts_at_ms: 1079000, ends_at_ms: 1081000 }, old, next, false);
  assert.equal(campusTime(next, retimed.starts_at_ms), '2026-09-07T23:59');
  assert.equal(campusTime(next, retimed.ends_at_ms), '2026-09-08T00:01');
});
