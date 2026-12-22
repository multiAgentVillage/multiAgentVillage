import test from 'node:test';
import assert from 'node:assert/strict';
import {
  createNewAgentDraft,
  experimentInput,
  makeDraft,
  maxAgentsForConfig,
  removeAgentFromDraft,
} from '../src/features/workbench/experiment-draft.ts';
import type { CampusConfig, CampusConfigV3 } from '../src/api/experiments.ts';

test('editing and copying an experiment preserves custom meal times without adding them to legacy drafts', () => {
  const original = { name: '清华园', schema_version: 3, agents: [], meal_hours: {
    breakfast: ['06:30', '09:00'], lunch: ['11:45', '12:55'], dinner: ['17:00', '19:30'],
  } } as unknown as CampusConfig;
  for (const id of ['test-id', undefined]) {
    const draft = makeDraft(original, '另存', id);
    assert.deepEqual((experimentInput(draft).config as CampusConfigV3).meal_hours, (original as CampusConfigV3).meal_hours);
  }
  const legacy = makeDraft({ name: '原实验', schema_version: 3, agents: [] } as unknown as CampusConfig, '另存');
  assert.equal('meal_hours' in experimentInput(legacy).config, false);
});

test('v3 roster helpers enforce Tsinghua 18-agent cap, pick open beds and unused sprites, and reassign hosts on delete', () => {
  const w2 = { schema_version: 2, agents: [] } as unknown as CampusConfig;
  assert.equal(maxAgentsForConfig(w2), null);

  const cfg = {
    name: '清华园',
    schema_version: 3,
    map_id: 'tsinghua-grid-v1',
    simulation_mode: 'hybrid',
    locations: [
      { location_id: 'dorm-301-beds', name: '301床位', position: { x: 0, y: 0 }, capacity: null },
      { location_id: 'dorm-303-beds', name: '303床位', position: { x: 32, y: 0 }, capacity: null },
    ],
    activities: [
      {
        activity_id: 'act-1',
        name: '学术茶话会',
        activity_type: 'hosted',
        host_agent_id: 'a1',
        location_id: 'dorm-301-beds',
        participant_location_ids: ['dorm-301-beds'],
        starts_at_ms: 0,
        ends_at_ms: 60000,
      },
    ],
    agents: [
      {
        agent_id: 'a1', name: '甲', biography: 'b', interests: ['读'], goals: ['学'],
        initial_location_id: 'dorm-303-beds', schedule: [], tier: 'core', sprite_key: 'student-1',
        initial_memories: [], relationships: { a2: '室友' },
      },
      {
        agent_id: 'a2', name: '乙', biography: 'b', interests: ['写'], goals: ['思'],
        initial_location_id: 'dorm-303-beds', schedule: [], tier: 'core', sprite_key: 'student-2',
        initial_memories: [], relationships: { a1: '室友' },
      },
    ],
  } as unknown as CampusConfigV3;

  assert.equal(maxAgentsForConfig(cfg), 18);
  assert.equal(maxAgentsForConfig({ ...cfg, map_id: 'campus-grid-v1' }), 25);

  assert.equal(maxAgentsForConfig(cfg, true), 18);
  assert.equal(maxAgentsForConfig({ ...cfg, map_id: 'campus-grid-v1' }, true), 26);

  const draft = makeDraft(cfg, '清华园');
  const created = createNewAgentDraft(draft, ['default', 'student-1', 'student-2', 'student-3']);
  assert.equal(created.agent_id, 'custom-agent-1');
  assert.equal(created.name, '新同学1');
  assert.equal(created.sprite_key, 'student-3');
  assert.equal(created.initial_location_id, 'dorm-303-beds');

  const removed = removeAgentFromDraft(draft, 0);
  assert.ok(removed);
  assert.equal(removed.nextDraft.agents.length, 1);
  assert.equal(removed.nextDraft.agents[0].agent_id, 'a2');
  assert.equal('a1' in (removed.nextDraft.agents[0].relationships ?? {}), false);
  assert.deepEqual(removed.reassignedActivities, ['学术茶话会']);
  assert.equal(removed.fallbackHostName, '乙');
  assert.equal((removed.nextDraft.config as CampusConfigV3).activities[0].host_agent_id, 'a2');

  // Cannot remove the last remaining agent
  assert.equal(removeAgentFromDraft(removed.nextDraft, 0), null);
});

test('removing a host skips the player and only requires a replacement for hosted activities', () => {
  const agents = ['host', 'player', 'next'].map(agent_id => ({
    agent_id, name: agent_id, tier: agent_id === 'player' ? 'player' : 'core', interests: [], goals: [],
  }));
  const cfg = { schema_version: 3, agents, activities: [
    { activity_id: 'a', name: '讲座', activity_type: 'hosted', host_agent_id: 'host' },
  ] } as unknown as CampusConfigV3;
  const removed = removeAgentFromDraft(makeDraft(cfg, 'test'), 0);
  assert.equal(removed?.fallbackHostName, 'next');
  const two = { ...cfg, agents: cfg.agents.slice(0, 2) };
  assert.equal(removeAgentFromDraft(makeDraft(two, 'test'), 0), null);
  const solo = removeAgentFromDraft(makeDraft({ ...two, activities: [] }, 'test'), 0);
  assert.equal(solo?.nextDraft.agents[0].tier, 'player');
});
