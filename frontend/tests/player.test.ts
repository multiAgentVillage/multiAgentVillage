import test from 'node:test';
import assert from 'node:assert/strict';
import { intentBody, joinableActivities, playerEnabled, rejection, tileAt } from '../src/features/player/controls.ts';
import { assignInitialSlotPositions, mutableStateFromRunView, DEFAULT_REPLAY_PROJECTOR } from '../src/features/workbench/replay/replay-projector.ts';
import type { RunState, DomainEvent } from '../src/api/simulation.ts';
import type { MapPublicView } from '../src/api/maps.ts';

const run = {
  status: 'RUNNING', sim_time_ms: 50, run_epoch: 3, player: { agent_id: 'player' },
  agents: [{ agent_id: 'ai', tier: 'core', plan_version: 11 },
           { agent_id: 'player', tier: 'player', plan_version: 2 }],
} as RunState;

test('point to world tile with camera coordinates and reject outside clicks', () => {
  const map = { tile_size_px: 32, width_tiles: 8, height_tiles: 4 };
  assert.deepEqual(tileAt(32, 31.9, map), { x: 1, y: 0 });
  assert.equal(tileAt(-1, 0, map), null);
  assert.equal(tileAt(256, 50, map), null);
  assert.equal(tileAt(0, 128, map), null);
});

test('only live and connected runs accept input', () => {
  assert.equal(playerEnabled(run, true, false), true);
  assert.equal(playerEnabled(run, false, false), false);
  assert.equal(playerEnabled(run, true, true), false);
  assert.equal(playerEnabled({ status: 'RUNNING' }, true, false), false);
  for (const status of ['PAUSED', 'FINISHED', 'FAILED', 'DRAFT', 'READY'] as const) {
    assert.equal(playerEnabled({ ...run, status }, true, false), false);
  }
});

test('player attends a live lecture from the audience, never the stage or a closed spot', () => {
  const lecture = {
    activity_id: 'tsinghua-lecture', name: '讲座', activity_type: 'hosted' as const,
    location_id: 'auditorium-stage', participant_location_ids: ['auditorium-seats'],
    host_agent_id: 'host', status: 'active', starts_at_ms: 50, ends_at_ms: 100,
  };
  const state = { ...run, activities: [lecture], locations: ['auditorium-stage', 'auditorium-seats'].map(
    location_id => ({ location_id, name: location_id, is_open: true, arena_id: 'hall', position: null }),
  ) };
  const me = { ...run.agents[1], location_id: 'auditorium-seats', arena_id: 'hall' };
  assert.deepEqual(joinableActivities(state, me), [lecture]);
  assert.deepEqual(joinableActivities(state, { ...me, location_id: 'auditorium-stage' }), []);
  assert.deepEqual(joinableActivities(state, { ...me, activity_id: lecture.activity_id }), []);
  assert.deepEqual(joinableActivities(state, { ...me, chatting_with: 'ai' }), []);
  assert.deepEqual(joinableActivities(state, { ...me, action: { type: 'MOVE' } as NonNullable<typeof me.action> }), []);
  for (const status of ['not_started', 'waiting_host', 'interrupted', 'ended', 'cancelled']) {
    assert.deepEqual(joinableActivities({ ...state, activities: [{ ...lecture, status }] }, me), []);
  }
  assert.deepEqual(joinableActivities({ ...state, sim_time_ms: 100 }, me), []);
  state.locations[1].is_open = false;
  assert.deepEqual(joinableActivities(state, me), []);
});

test('open activities use their listed spots while legacy ones still allow the same arena', () => {
  const main = { location_id: 'a', name: 'A', is_open: true, arena_id: 'hall', position: null };
  const legacy = { activity_id: 'coffee', name: '咖啡', location_id: 'a', starts_at_ms: 0, ends_at_ms: 99 };
  const open = { ...legacy, activity_id: 'open', activity_type: 'open' as const, status: 'open' };
  const state = { ...run, activities: [legacy, open], locations: [main] };
  const me = { ...run.agents[1], location_id: 'b', arena_id: 'hall' };
  assert.deepEqual(joinableActivities(state, me), [legacy]);
  assert.deepEqual(joinableActivities(state, { ...me, location_id: 'a' }), [legacy, open]);
});

test('only intent and sample versions leave the browser', () => {
  const intent = { action: 'MOVE' as const, target_tile: [3, 4] as [number, number] };
  assert.deepEqual(intentBody(run, 'id', intent), {
    request_id: 'id', sim_time_ms: 50, run_epoch: 3, plan_version: 2, intent,
  });
  assert.throws(() => intentBody({ ...run, player: null }, 'id', intent));
  assert.match(rejection('stale_object'), /移动/);
});

test('assign AI slots first even when the generated player ID sorts first', () => {
  const map = { tile_size_px: 32, spots: [
    { location_id: 'room', slots: [{ x: 2, y: 2 }, { x: 3, y: 2 }] },
  ] } as MapPublicView;
  const pos = assignInitialSlotPositions(map, [
    { agent_id: 'a', tier: 'player', initial_location_id: 'room' },
    { agent_id: 'z', tier: 'core', initial_location_id: 'room' },
  ]);
  assert.equal(pos.a.tile_x, 3);
  assert.equal(pos.z.tile_x, 2);
});

test('replay preserves the actor, free-tile arrival and the server dialogue lease', () => {
  const state = mutableStateFromRunView({ ...run, locations: [], last_seq: 0 });
  const me = state.agents.get('player')!;
  me.agent.location_id = 'old';
  const apply = (type: string, seq: number, payload: DomainEvent['payload']) =>
    DEFAULT_REPLAY_PROJECTOR.apply(state, { type, seq, sim_time_ms: seq * 100,
      payload: { agent_id: 'player', ...payload } } as DomainEvent);
  apply('DecisionRecorded', 1, { action: 'MOVE', source: 'human', target: null });
  apply('ActionStarted', 2, { type: 'MOVE', action_id: 'move', started_at_ms: 200, ends_at_ms: 300,
    from_location_id: 'old', to_location_id: null, segments: [
      { route_id: 'grid', duration_ms: 100, path: [{ x: 16, y: 16 }, { x: 48, y: 16 }] },
    ] });
  apply('AgentArrived', 3, { location_id: null, arena_id: 'outside', action_id: 'move' });
  assert.equal(me.agent.last_decision?.source, 'human');
  assert.equal(me.agent.position?.x, 48);
  assert.equal(me.agent.location_id, null);
  assert.equal(me.agent.arena_id, 'outside');
  apply('ActionStarted', 4, { type: 'TALK', target_agent_id: 'ai', conversation_id: 'chat',
    action_id: 'talk', ends_at_ms: 1000, locked_until_ms: 76000 });
  assert.equal(me.activeConversation?.lockedUntilMs, 76000);
});
