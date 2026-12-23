import test from 'node:test';
import assert from 'node:assert/strict';
import {
  changeDecisionSettings,
  memoryControl,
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


test('cognition toggles omit the property from requests and preserve days within this draft only', () => {
  const cfg = { schema_version: 3, agents: [], simulation_mode: 'hybrid', campus_clock: {},
    cognition: {version: 1, budget_days: 2} } as unknown as CampusConfigV3;
  const start = makeDraft(cfg, '清华园');
  const edited = changeDecisionSettings(start, false, { days: 3 });
  const off = changeDecisionSettings(edited, false, { enabled: false });
  assert.deepEqual(memoryControl(off, false), { disabled: false, value: 'off' });
  const payload = experimentInput(off);
  assert.ok(!('cognition' in payload.config));
  assert.doesNotMatch(JSON.stringify(payload), /cognition|memoryPreference|budget_days/);
  const rule = changeDecisionSettings(off, false, {mode: 'rule'});
  const back = changeDecisionSettings(rule, false, {mode: 'hybrid'});
  assert.equal(memoryControl(rule, false), null);
  assert.ok(!('cognition' in back.config));
  const on = changeDecisionSettings(back, false, {enabled: true});
  assert.deepEqual((experimentInput(on).config as CampusConfigV3).cognition, {version: 1, budget_days: 3});
  const pure = changeDecisionSettings(on, false, {mode: 'rule'});
  assert.ok(!('cognition' in pure.config));
  assert.deepEqual(changeDecisionSettings(pure, false, {mode:'hybrid'}).config, on.config);
  assert.deepEqual(memoryControl(on, true), { disabled: true, value: 'on' });
  assert.equal(changeDecisionSettings(on, true, {enabled:false}), on);
  assert.equal(changeDecisionSettings(on, true, {days: 9}), on);
  const legacy = makeDraft(payload.config, '旧模板');
  assert.deepEqual((changeDecisionSettings(legacy, false, {enabled:true}).config as CampusConfigV3).cognition,
    {version:1, budget_days:1});
  assert.equal(memoryControl(makeDraft({...cfg, campus_clock: null}, '其他校园'), false), null);
});
