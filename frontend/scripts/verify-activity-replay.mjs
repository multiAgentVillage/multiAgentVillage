// Local verification for an isolated, already seeded API. No model or write endpoints.
import assert from 'node:assert/strict';
import { ReplayTimelineStore } from '../src/features/workbench/replay/replay-projector.ts';

const base = new URL(process.argv[2] ?? 'http://127.0.0.1:8000');
assert.ok(['localhost', '127.0.0.1'].includes(base.hostname));
const read = async path => {
  const response = await fetch(new URL(path, base), { redirect: 'error' });
  assert.equal(response.status, 200);
  return response.json();
};
const run = process.argv[3] || (await read('/runs?limit=1')).items[0].run_id;
const path = '/runs/' + encodeURIComponent(run);
const meta = await read(path + '/replay/meta');
const events = [];
while (events.length < meta.total_seq) {
  const page = await read(path + '/replay/events?limit=1000&after_seq=' + events.length + '&to_seq=' + meta.total_seq);
  assert.ok(page.items.length);
  events.push(...page.items);
}
const store = new ReplayTimelineStore(meta, { keyframeStride: 3 });
store.appendEvents(events);
const checkpoints = new Set([0, meta.total_seq]);
for (const { seq, payload } of events) {
  if (payload.public_speech || payload.activity_id || payload.experience?.activity_id) {
    checkpoints.add(seq - 1);
    checkpoints.add(seq);
  }
}
const roles = state => state.agents.map(a => [a.agent_id, a.activity_id ?? null, a.activity_role ?? null]);
for (const seq of checkpoints) {
  const backend = await read(path + '/replay/state?seq=' + seq);
  const projected = store.projectAtSeq(seq, backend.sim_time_ms);
  assert.equal(projected.seq, backend.seq);
  assert.deepEqual(projected.run.activities, backend.state.activities);
  assert.deepEqual(roles(projected.run), roles(backend.state));
  assert.deepEqual(projected.visibleEvents.filter(e => e.payload.public_speech).map(e => e.seq),
    events.filter(e => e.seq <= seq && e.payload.public_speech).map(e => e.seq));
}
assert.ok(events.some(e => e.payload.public_speech), 'requires a run with a public speech');
console.log(`Compared ${checkpoints.size} watermarks across ${events.length} events.`);
