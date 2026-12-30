import test from 'node:test';
import assert from 'node:assert/strict';
import {
  changeDecisionSettings,
  limitTeacherDraft,
  memoryControl,
  createNewAgentDraft,
  experimentInput,
  makeDraft,
  maxAgentsForConfig,
  MAX_RELATIONSHIPS_PER_AGENT,
  nextRelationshipRowKey,
  removeAgentFromDraft,
  syncRelationshipToPeer,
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
  assert.deepEqual(removed.nextDraft.agents[0].relationships, []);
  assert.deepEqual(removed.reassignedActivities, ['学术茶话会']);
  assert.equal(removed.fallbackHostName, '乙');
  assert.equal((removed.nextDraft.config as CampusConfigV3).activities[0].host_agent_id, 'a2');

  // Cannot remove the last remaining agent
  assert.equal(removeAgentFromDraft(removed.nextDraft, 0), null);
});

test('v3 relationship editor helpers normalize legacy names, sync bidirectionally, clean up deletes, and enforce caps', () => {
  const cfg = {
    name: '清华园',
    schema_version: 3,
    map_id: 'tsinghua-grid-v1',
    simulation_mode: 'hybrid',
    locations: [{ location_id: 'dorm-301-beds', name: '301床位', position: { x: 0, y: 0 }, capacity: null }],
    activities: [],
    agents: [
      {
        agent_id: 'a1', name: '李沐', biography: 'b', interests: ['读'], goals: ['学'],
        initial_location_id: 'dorm-301-beds', schedule: [], tier: 'core', sprite_key: 'student-1',
        initial_memories: [], relationships: { '王悦': '301室友', '校外导师': '毕设指导' },
      },
      {
        agent_id: 'a2', name: '王悦', biography: 'b', interests: ['画'], goals: ['写生'],
        initial_location_id: 'dorm-301-beds', schedule: [], tier: 'core', sprite_key: 'student-2',
        initial_memories: [], relationships: {},
      },
      {
        agent_id: 'a3', name: '顾泽', biography: 'b', interests: ['写'], goals: ['约稿'],
        initial_location_id: 'dorm-301-beds', schedule: [], tier: 'core', sprite_key: 'student-3',
        initial_memories: [], relationships: { '李沐': '校报搭档' },
      },
    ],
  } as unknown as CampusConfigV3;

  // Legacy Chinese name '王悦' normalizes to agent_id 'a2'; external key '校外导师' is preserved.
  const draft = makeDraft(cfg, '清华园');
  assert.deepEqual(
    draft.agents[0].relationships.map(({ target, description }) => ({ target, description })),
    [{ target: 'a2', description: '301室友' }, { target: '校外导师', description: '毕设指导' }],
  );

  // One-click sync adds reverse entry on 王悦 targeting a1, then updates when synced again.
  const synced1 = syncRelationshipToPeer(draft, 0, 'a2', '301室友');
  assert.equal(synced1.status, 'added');
  assert.equal(synced1.peerName, '王悦');
  assert.deepEqual(
    synced1.nextDraft.agents[1].relationships.map(({ target, description }) => ({ target, description })),
    [{ target: 'a1', description: '301室友' }],
  );
  const synced2 = syncRelationshipToPeer(synced1.nextDraft, 0, 'a2', '301室友与采风搭档');
  assert.equal(synced2.status, 'updated');
  assert.equal(synced2.nextDraft.agents[1].relationships[0].description, '301室友与采风搭档');

  // External / blank descriptions cannot sync.
  assert.equal(syncRelationshipToPeer(synced2.nextDraft, 0, '校外导师', '毕设指导').status, 'invalid');
  assert.equal(syncRelationshipToPeer(synced2.nextDraft, 0, 'a2', '   ').status, 'invalid');

  // Serialization drops empty rows, trims descriptions, and respects 20-item cap.
  const withBlank = {
    ...synced2.nextDraft,
    agents: synced2.nextDraft.agents.map((a, idx) => idx === 0
      ? { ...a, relationships: [...a.relationships, { key: nextRelationshipRowKey(), target: 'a3', description: '   ' }] }
      : a),
  };
  const payload = experimentInput(withBlank).config as CampusConfigV3;
  assert.deepEqual(payload.agents[0].relationships, { a2: '301室友', '校外导师': '毕设指导' });
  assert.deepEqual(payload.agents[1].relationships, { a1: '301室友与采风搭档' });

  // Deleting 李沐 cleans up BOTH agent_id-keyed (on 王悦) and legacy-name-keyed (on 顾泽) references.
  const withLegacyNameOnThird = {
    ...synced2.nextDraft,
    agents: synced2.nextDraft.agents.map((a, idx) => idx === 2
      ? { ...a, relationships: [{ key: nextRelationshipRowKey(), target: '李沐', description: '校报搭档' }] }
      : a),
  };
  const removed = removeAgentFromDraft(withLegacyNameOnThird, 0);
  assert.ok(removed);
  assert.deepEqual(removed.nextDraft.agents[0].relationships, []);
  assert.deepEqual(removed.nextDraft.agents[1].relationships, []);

  // Peer at 20-relationship limit refuses additional sync cleanly.
  const fullPeerDraft = {
    ...draft,
    agents: draft.agents.map((a, idx) => idx === 1
      ? {
          ...a,
          relationships: Array.from({ length: MAX_RELATIONSHIPS_PER_AGENT }, (_, i) => ({
            key: nextRelationshipRowKey(), target: `other-${i}`, description: '同学',
          })),
        }
      : a),
  };
  assert.equal(syncRelationshipToPeer(fullPeerDraft, 0, 'a2', '301室友').status, 'limit');

  // W2 configs omit relationships on serialization.
  const w2 = makeDraft({
    schema_version: 2, name: 'W2', seed: 1, locations: [], routes: [], activities: [],
    agents: [{ agent_id: 'a1', name: '甲', biography: 'b', interests: ['读'], goals: ['学'], initial_location_id: 'l1', schedule: [] }],
  } as unknown as CampusConfig, 'W2');
  assert.equal('relationships' in experimentInput(w2).config.agents[0], false);
});


test('teacher budgets never raise a template ceiling or edit the original', () => {
  const cfg = { schema_version: 3, agents: [], simulation_mode: 'hybrid', campus_clock: {},
    cognition: {version:1,budget_days:2}, budget:{max_model_requests:37} } as unknown as CampusConfigV3;
  const start = makeDraft(cfg, '清华园');
  const copy = (limit: number) => limitTeacherDraft(start, limit).config as CampusConfigV3;
  assert.equal(copy(0).simulation_mode,'rule');
  assert.equal(copy(0).cognition,undefined);
  assert.equal(copy(0).budget.max_model_requests,0);
  assert.equal(copy(12).budget.max_model_requests,12);
  assert.equal(copy(44).budget.max_model_requests,37);
  assert.equal(limitTeacherDraft(start,undefined),start);
  assert.equal(cfg.budget.max_model_requests,37);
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
