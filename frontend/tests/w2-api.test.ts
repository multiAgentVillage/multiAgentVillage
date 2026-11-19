import assert from 'node:assert/strict';
import test from 'node:test';
import { ApiError } from '../src/api/client.ts';
import { jsonRequest, saveExperiment, createRun, submitControl, getRunState, listEvents } from '../src/api/simulation.ts';
import { campusTemplate } from '../src/mocks/fixtures.ts';

class MemoryStorage {
  values = new Map<string, string>();
  getItem(key: string) { return this.values.get(key) ?? null; }
  setItem(key: string, value: string) { this.values.set(key, value); }
  removeItem(key: string) { this.values.delete(key); }
}
Object.defineProperty(globalThis, 'window', { value: { location: { search: '?mock=1' } }, configurable: true });
Object.defineProperty(globalThis, 'navigator', { value: { onLine: true }, configurable: true });
Object.defineProperty(globalThis, 'localStorage', { value: new MemoryStorage(), configurable: true });
Object.defineProperty(globalThis, 'sessionStorage', { value: new MemoryStorage(), configurable: true });

test('HTTP client preserves 422 loc paths, non-JSON failures and cancellation', async () => {
  window.location.search = '';
  const original = globalThis.fetch;
  try {
    globalThis.fetch = async () => new Response(JSON.stringify({ detail: [{ loc: ['body', 'config', 'agents', 0, 'schedule'], msg: 'invalid time', type: 'value_error' }] }), { status: 422 });
    await assert.rejects(jsonRequest('/x'), (e: unknown) => e instanceof ApiError && e.status === 422 && e.fields[0].loc[3] === 0);
    globalThis.fetch = async () => new Response('bad gateway', { status: 503 });
    await assert.rejects(jsonRequest('/x'), (e: unknown) => e instanceof ApiError && e.status === 503);
    globalThis.fetch = async (_url, init) => { assert.ok(init?.signal?.aborted); throw new DOMException('Aborted', 'AbortError'); };
    await assert.rejects(jsonRequest('/x', { signal: AbortSignal.abort() }), { name: 'AbortError' });
  } finally { globalThis.fetch = original; window.location.search = '?mock=1'; }
});
test('Mock transport: normalized IDs, idempotent creation, conflicts and independent run snapshots', async () => {
  const config = structuredClone(campusTemplate);
  const exp = await saveExperiment('test-exp', 'first', config, false);
  assert.notEqual(exp.config.agents[0].agent_id, config.agents[0].agent_id);
  assert.equal((await saveExperiment('test-exp', 'first', config, false)).experiment_id, exp.experiment_id);
  await assert.rejects(saveExperiment('test-exp', 'other', config, false), (e: unknown) => e instanceof ApiError && e.status === 409);
  const run = await createRun({ run_id: 'test-run', experiment_id: exp.experiment_id });
  assert.equal(run.status, 'DRAFT');
  assert.equal((await createRun({ run_id: 'test-run', experiment_id: exp.experiment_id })).run_id, run.run_id);
  exp.config.agents[0].initial_location_id = 'library';
  await saveExperiment('test-exp', 'edited', exp.config, true);
  assert.equal((await getRunState('test-run')).agents[0].location_id, 'teaching-building');
  await createRun({ run_id: 'test-run-new', experiment_id: exp.experiment_id });
  assert.equal((await getRunState('test-run-new')).agents[0].location_id, 'library');
});
test('lost control response retries once-applied command, exact event causation, no-op and rejection', async () => {
  const request = { request_id: 'validate-one', type: 'ValidateConfig', schema_version: 1, payload: {} } as const;
  sessionStorage.setItem('mock-next-fault', 'lost');
  await assert.rejects(submitControl('test-run', request), /响应丢失/);
  const r = await submitControl('test-run', request);
  for (let i = 0; i < 10; i++) assert.equal((await submitControl('test-run', request)).command_id, r.command_id);
  const page = await listEvents('test-run', 0);
  assert.equal(page.items.filter(e => e.type === 'ConfigValidated').length, 1);
  assert.equal(page.items[0].causation_id, r.command_id);
  const noop = await submitControl('test-run', { ...request, request_id: 'validate-two' });
  assert.equal(noop.reason, 'already_ready'); assert.deepEqual(noop.result_event_ids, []);
  const rejected = await submitControl('test-run', { ...request, request_id: 'bad-pause', type: 'PauseRun' });
  assert.equal(rejected.status, 'rejected');
  await assert.rejects(submitControl('test-run', { ...request, type: 'StartRun' }), (e: unknown) => e instanceof ApiError && e.status === 409);
});
