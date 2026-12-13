import assert from 'node:assert/strict';
import test from 'node:test';
import type { DomainEvent } from '../src/api/simulation.ts';
import {
  appendContiguousEvents,
  confirmationEventsFromFeed,
  findAppliedNotice,
  makeNoticeRequest,
} from '../src/features/workbench/event-state.ts';

function event(seq: number, overrides: Partial<DomainEvent> = {}): DomainEvent {
  return {
    event_id: `evt-${seq}`, run_id: 'run-a', seq, type: 'NoticePublished',
    schema_version: 1, sim_time_ms: 0, occurred_at: '2026-11-05T00:00:00Z',
    correlation_id: 'cmd-a', causation_id: 'cmd-a', payload: { content: '活动通知' },
    ...overrides,
  };
}

test('incremental pages stay ordered and duplicate deliveries have one effect', () => {
  const first = appendContiguousEvents({ items: [], lastSeq: 0 }, [event(2), event(1)], 'run-a');
  const second = appendContiguousEvents(first, [event(2), event(3), event(3)], 'run-a');
  assert.deepEqual(second.items.map((item) => item.seq), [1, 2, 3]);
  assert.equal(second.lastSeq, 3);
  assert.equal(first.lastSeq, 2);
});

test('a missing seq never advances the saved cursor or mutates cached events', () => {
  const original = { items: [event(1)], lastSeq: 1 };
  assert.throws(() => appendContiguousEvents(original, [event(2), event(4)], 'run-a'), /不连续/);
  assert.equal(original.lastSeq, 1);
  assert.equal(original.items.length, 1);
});

test('a seq collision or changed event sequence is rejected', () => {
  const original = { items: [event(1)], lastSeq: 1 };
  assert.throws(() => appendContiguousEvents(original, [event(1, { event_id: 'evt-other' })], 'run-a'), /不同事件/);
  assert.throws(() => appendContiguousEvents(original, [event(2, { event_id: 'evt-1' })], 'run-a'), /序号发生变化/);
});

test('a stale response from another run cannot enter the selected feed', () => {
  assert.throws(() => appendContiguousEvents({ items: [], lastSeq: 0 }, [event(1, { run_id: 'run-b' })], 'run-a'), /其他运行/);
});

test('only a NoticePublished caused by this exact command proves application', () => {
  assert.equal(findAppliedNotice([], 'cmd-a'), undefined);
  assert.equal(findAppliedNotice([event(1, { causation_id: 'cmd-b' })], 'cmd-a'), undefined);
  assert.equal(findAppliedNotice([event(1, { type: 'ActionRejected' })], 'cmd-a'), undefined);
  assert.equal(findAppliedNotice([event(1)], undefined), undefined);
  assert.equal(findAppliedNotice([event(1)], 'cmd-a')?.event_id, 'evt-1');
});

test('reusing a request preserves its identifier and exact original notice text', () => {
  const text = '  本周读书会\n请准时参加。 ';
  const request = makeNoticeRequest(text, 'request-original');
  assert.equal(JSON.stringify(request), JSON.stringify(makeNoticeRequest(text, 'request-original')));
  assert.equal(request.payload.content, text);
  assert.deepEqual(request.payload.recipient_agent_ids, []);
  assert.equal(request.type, 'PublishNotice');
  assert.equal(request.schema_version, 1);

  const targeted = makeNoticeRequest('定向测试', 'req-targeted', ['zhao-hang', 'chen-yu', 'zhao-hang', '']);
  assert.deepEqual(targeted.payload.recipient_agent_ids, ['zhao-hang', 'chen-yu']);
});

test('bounded sliding window evicts old events while preserving contiguous seq and command confirmations', () => {
  const initialEvents: DomainEvent[] = [
    event(1, { type: 'RunStarted', causation_id: 'cmd-start' }),
    event(2, { type: 'NoticePublished', causation_id: 'cmd-notice-1' }),
    ...Array.from({ length: 12 }, (_, idx) => event(idx + 3, {
      type: 'AgentArrived',
      causation_id: `cmd-move-${idx}`,
    })),
  ];
  const feed = appendContiguousEvents({ items: [], lastSeq: 0 }, initialEvents, 'run-a', 5);
  assert.equal(feed.lastSeq, 14);
  assert.equal(feed.items.length, 5);
  assert.deepEqual(feed.items.map((e) => e.seq), [10, 11, 12, 13, 14]);

  // Evicted RunStarted & NoticePublished remain available via confirmationEventsFromFeed
  const confirmations = confirmationEventsFromFeed(feed);
  assert.equal(findAppliedNotice(confirmations, 'cmd-notice-1')?.seq, 2);
  assert.ok(confirmations.some((e) => e.type === 'RunStarted' && e.causation_id === 'cmd-start'));

  // Contiguous next event appends cleanly; gap still throws; old evicted seq duplicate is ignored safely
  const next = appendContiguousEvents(feed, [event(1, { type: 'RunStarted', causation_id: 'cmd-start' }), event(15, { type: 'AgentArrived' })], 'run-a', 5);
  assert.equal(next.lastSeq, 15);
  assert.equal(next.items.length, 5);
  assert.throws(() => appendContiguousEvents(next, [event(17, { type: 'AgentArrived' })], 'run-a', 5), /不连续/);
});
