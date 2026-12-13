import type { DomainEvent } from '../../api/simulation.ts';

export const MAX_RETAINED_EVENTS = 1_000;
const MAX_RETAINED_CONFIRMATIONS = 64;
const CONFIRMATION_EVENT_TYPES = new Set([
  'ConfigValidated',
  'RunStarted',
  'RunPaused',
  'RunResumed',
  'RunStopped',
  'NoticePublished',
]);

export interface EventFeed {
  items: DomainEvent[];
  lastSeq: number;
  retainedConfirmations?: DomainEvent[];
}

/** Never skip a missing seq: the next request must still start before the gap. */
export function appendContiguousEvents(
  feed: EventFeed,
  incoming: DomainEvent[],
  runId: string,
  maxItems: number = MAX_RETAINED_EVENTS,
): EventFeed {
  if (incoming.length === 0) return feed;
  const byId = new Map<string, number>();
  const bySeq = new Map<number, string>();
  for (const existing of feed.retainedConfirmations ?? []) {
    byId.set(existing.event_id, existing.seq);
    bySeq.set(existing.seq, existing.event_id);
  }
  for (const existing of feed.items) {
    byId.set(existing.event_id, existing.seq);
    bySeq.set(existing.seq, existing.event_id);
  }
  const oldestRetainedSeq = feed.items.length > 0 ? feed.items[0].seq : feed.lastSeq + 1;
  const items = [...feed.items];
  const confirmations = [...(feed.retainedConfirmations ?? [])];
  let lastSeq = feed.lastSeq;
  let mutated = false;

  for (const event of [...incoming].sort((a, b) => a.seq - b.seq)) {
    if (event.run_id !== runId) throw new Error('收到其他运行的事件，已停止合并。');
    const knownSeq = byId.get(event.event_id);
    if (knownSeq !== undefined) {
      if (knownSeq !== event.seq) throw new Error('事件标识对应的序号发生变化。');
      continue;
    }
    const knownId = bySeq.get(event.seq);
    if (knownId !== undefined) {
      if (knownId !== event.event_id) throw new Error('同一事件序号对应了不同事件。');
      continue;
    }
    if (event.seq <= lastSeq && event.seq < oldestRetainedSeq) {
      // Already applied and evicted from the bounded sliding window.
      continue;
    }
    if (event.seq !== lastSeq + 1) throw new Error('事件暂不连续，正在等待完整补拉。');
    items.push(event);
    byId.set(event.event_id, event.seq);
    bySeq.set(event.seq, event.event_id);
    lastSeq = event.seq;
    mutated = true;
  }

  if (!mutated) return feed;

  const limit = Math.max(1, maxItems);
  let boundedItems = items;
  if (items.length > limit) {
    const overflowCount = items.length - limit;
    const evicted = items.slice(0, overflowCount);
    boundedItems = items.slice(overflowCount);
    const seenConfirm = new Set(confirmations.map((ev) => ev.event_id));
    for (const ev of evicted) {
      if (CONFIRMATION_EVENT_TYPES.has(ev.type) && !seenConfirm.has(ev.event_id)) {
        confirmations.push(ev);
        seenConfirm.add(ev.event_id);
      }
    }
    if (confirmations.length > MAX_RETAINED_CONFIRMATIONS) {
      confirmations.splice(0, confirmations.length - MAX_RETAINED_CONFIRMATIONS);
    }
  }

  return confirmations.length > 0
    ? { items: boundedItems, lastSeq, retainedConfirmations: confirmations }
    : { items: boundedItems, lastSeq };
}

/** Combine sliding-window events with retained control/notice confirmations for command proof. */
export function confirmationEventsFromFeed(feed?: EventFeed): DomainEvent[] {
  if (!feed) return [];
  if (!feed.retainedConfirmations?.length) return feed.items;
  return [...feed.retainedConfirmations, ...feed.items];
}

/** A command receipt alone is insufficient proof that the notice took effect. */
export function findAppliedNotice(events: DomainEvent[], commandId: string | undefined) {
  return commandId ? events.find((event) =>
    event.type === 'NoticePublished' && event.causation_id === commandId,
  ) : undefined;
}

export function makeNoticeRequest(content: string, requestId: string, recipientAgentIds: string[] = []) {
  const uniqueRecipients = Array.from(
    new Set(recipientAgentIds.filter((id) => typeof id === 'string' && id.trim().length > 0)),
  );
  return {
    request_id: requestId, type: 'PublishNotice' as const, schema_version: 1 as const,
    payload: { content, recipient_agent_ids: uniqueRecipients },
  };
}

/** Request IDs are correlation keys, including when a teaching host uses HTTP. */
export function newRequestId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const entropy = globalThis.crypto?.getRandomValues(new Uint32Array(4));
  return `request-${Date.now().toString(36)}-${entropy
    ? Array.from(entropy, (part) => part.toString(16).padStart(8, '0')).join('')
    : `${Math.random().toString(36).slice(2)}${Math.random().toString(36).slice(2)}`}`;
}
