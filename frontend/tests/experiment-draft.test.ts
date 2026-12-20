import test from 'node:test';
import assert from 'node:assert/strict';
import { experimentInput, makeDraft } from '../src/features/workbench/experiment-draft.ts';

test('editing and copying an experiment preserves custom meal times without adding them to legacy drafts', () => {
  const original = { name: '清华园', schema_version: 3, agents: [], meal_hours: {
    breakfast: ['06:30', '09:00'], lunch: ['11:45', '12:55'], dinner: ['17:00', '19:30'],
  } };
  for (const id of ['test-id', undefined]) {
    const draft = makeDraft(original, '另存', id);
    assert.deepEqual(experimentInput(draft).config.meal_hours, original.meal_hours);
  }
  const legacy = makeDraft({ name: '原实验', schema_version: 3, agents: [] }, '另存');
  assert.equal('meal_hours' in experimentInput(legacy).config, false);
});
