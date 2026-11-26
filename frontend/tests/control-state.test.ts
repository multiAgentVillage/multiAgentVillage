import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { CommandReceipt, DomainEvent } from '../src/api/simulation.ts';
import { findAppliedControl, isUnchangedControl } from '../src/features/workbench/control-state.ts';

function event(type: string, causation_id: string): DomainEvent {
  return { type, causation_id, event_id: 'e1', run_id: 'r1', seq: 1, schema_version: 1,
    sim_time_ms: 0, occurred_at: '2026-11-19T00:00:00Z', correlation_id: 'request', payload: {} };
}

test('controls require the event type and exact causation, including recovery resume', () => {
  const unrelated = event('RunStarted', 'another-command');
  const wrongType = event('RunPaused', 'command');
  const recovery = event('RunStarted', 'command');
  assert.equal(findAppliedControl([unrelated, wrongType], 'ResumeRun', 'command'), undefined);
  assert.equal(findAppliedControl([unrelated, wrongType, recovery], 'ResumeRun', 'command'), recovery);
  assert.equal(findAppliedControl([recovery], 'PauseRun', 'command'), undefined);
});

test('only the contracted applied receipt with empty results confirms an unchanged control', () => {
  const receipt: CommandReceipt = { command_id: 'c1', status: 'applied', result_event_ids: [], reason: 'already_ready' };
  assert.equal(isUnchangedControl('ValidateConfig', receipt), true);
  assert.equal(isUnchangedControl('StartRun', receipt), false);
  assert.equal(isUnchangedControl('ValidateConfig', { ...receipt, result_event_ids: ['e1'] }), false);
  assert.equal(isUnchangedControl('ValidateConfig', { ...receipt, status: 'rejected' }), false);
});
