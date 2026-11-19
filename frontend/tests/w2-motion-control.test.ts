import assert from 'node:assert/strict';
import test from 'node:test';
import { alongPath, agentPosition, displayTime } from '../src/features/workbench/motion.ts';
import { controlOutcome, allowed } from '../src/features/workbench/control-state.ts';
import { fixedSnapshot } from '../src/mocks/fixtures.ts';
import type { CommandReceipt, DomainEvent } from '../src/api/simulation.ts';

test('polyline uses distance rather than point index, clamps ends and handles empty/zero length', () => {
  assert.deepEqual(alongPath([{ x: 0, y: 0 }, { x: 10, y: 0 }, { x: 10, y: 90 }], .5), { x: 10, y: 40 });
  assert.deepEqual(alongPath([{ x: 1, y: 2 }], 5), { x: 1, y: 2 });
  assert.deepEqual(alongPath([], .5), { x: 0, y: 0 });
  assert.deepEqual(alongPath([{ x: 1, y: 2 }, { x: 1, y: 2 }], 0), { x: 1, y: 2 });
});
test('fixed 5000–15000 MOVE interpolates at 9000; paused/disconnected/terminal clocks never advance', () => {
  const run = fixedSnapshot('RUNNING');
  const p = agentPosition(run.agents[0], 9000)!;
  assert.ok(Math.abs(p.x - 300) < .00001); assert.ok(Math.abs(p.y - 68) < .00001);
  assert.equal(displayTime(run, 1000, true), 10000);
  assert.equal(displayTime(run, 100000, false), 9000);
  for (const status of ['PAUSED', 'FINISHED', 'FAILED'] as const) assert.equal(displayTime({ ...run, status }, 999999, true), 9000);
});
test('segments consume their individual durations; arrival clamps and static final position survives', () => {
  const a = fixedSnapshot('RUNNING').agents[0];
  a.action!.segments = [{ route_id: 'a', path: [{ x: 0, y: 0 }, { x: 100, y: 0 }], duration_ms: 1000 }, { route_id: 'b', path: [{ x: 100, y: 0 }, { x: 100, y: 100 }], duration_ms: 3000 }];
  assert.deepEqual(agentPosition(a, 7500), { x: 100, y: 50 });
  assert.deepEqual(agentPosition(a, 100000), { x: 100, y: 100 });
  const stopped = fixedSnapshot('FINISHED').agents[0]; assert.equal(stopped.location_id, null); assert.deepEqual(agentPosition(stopped, 100000), stopped.position);
});
const receipt: CommandReceipt = { command_id: 'mine', status: 'applied', reason: null, result_event_ids: ['e'] };
const event = (type: string, cause = 'mine') => ({ event_id: 'e', type, causation_id: cause }) as DomainEvent;
test('control requires its own lifecycle event; receipt alone and foreign commands cannot confirm', () => {
  assert.equal(controlOutcome('PauseRun', receipt, []), 'waiting');
  assert.equal(controlOutcome('PauseRun', receipt, [event('RunPaused', 'other')]), 'waiting');
  assert.equal(controlOutcome('PauseRun', receipt, [event('RunStopped')]), 'waiting');
  assert.equal(controlOutcome('PauseRun', receipt, [event('RunPaused')]), 'applied');
});
test('Resume accepts first-start recovery; exact no-op receipts finish without events', () => {
  assert.equal(controlOutcome('ResumeRun', receipt, [event('RunStarted')]), 'applied');
  assert.equal(controlOutcome('ResumeRun', receipt, [event('RunResumed')]), 'applied');
  assert.equal(controlOutcome('PauseRun', { ...receipt, result_event_ids: [], reason: 'already_paused' }, []), 'noop');
  assert.equal(controlOutcome('PauseRun', { ...receipt, result_event_ids: [], reason: 'already_running' }, []), 'waiting');
  assert.equal(controlOutcome('PauseRun', { ...receipt, status: 'rejected', reason: 'invalid_run_state' }, []), 'rejected');
  assert.deepEqual(allowed.DRAFT, ['ValidateConfig']); assert.deepEqual(allowed.FINISHED, []);
});
