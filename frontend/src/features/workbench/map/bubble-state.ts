import type { AgentSummary, DomainEvent, RunState } from '../../../api/simulation.ts';
import { sanitizeDisplayEmoji } from './overlay-helpers.ts';
import type { SpeechBubbleModel } from './types.ts';

export const BUBBLE_DEFAULT_DURATION_MS = 4_500;
export const BUBBLE_FADE_MS = 600;
export const BUBBLE_MAX_CHARS = 160;
export const MAX_CONCURRENT_BUBBLES = 8;

export interface ExtractBubbleOptions {
  durationMs?: number;
  fadeMs?: number;
  previewEvents?: readonly DomainEvent[];
  selectedAgentId?: string;
  maxBubbles?: number;
  inView?:ReadonlySet<string>;
}

/**
 * Pre-filters recent private and public speech events when the feed changes so the
 * 60fps Phaser loop never scans thousands of historical events every frame.
 */
export function indexDialogueEvents(
  events: readonly DomainEvent[],
  maxEvents: number = 80,
): DomainEvent[] {
  const result: DomainEvent[] = [];
  for (let i = events.length - 1; i >= 0 && result.length < maxEvents; i -= 1) {
    const event = events[i];
    if (event.type === 'MessageDelivered' || event.payload.public_speech) {
      result.push(event);
    }
  }
  result.reverse();
  return result;
}

export function normalizeBubbleText(raw: unknown): string {
  if (typeof raw !== 'string') return '';
  const cleaned = raw.replace(/\r\n?/g, '\n').trim();
  if (!cleaned) return '';
  if (Array.from(cleaned).length <= BUBBLE_MAX_CHARS) return cleaned;
  return `${Array.from(cleaned).slice(0, BUBBLE_MAX_CHARS - 1).join('')}…`;
}

/**
 * Extracts active speech bubbles strictly from authoritative speech
 * events (plus optional DEV-only read-only preview events) using simulation display time.
 * Because expiration is tied to `displayTimeMs`, bubbles freeze automatically on pause/offline.
 */
export function extractSpeechBubbles(
  events: readonly DomainEvent[],
  agents: readonly AgentSummary[],
  displayTimeMs: number,
  options: ExtractBubbleOptions = {},
): SpeechBubbleModel[] {
  const durationMs = options.durationMs ?? BUBBLE_DEFAULT_DURATION_MS;
  const fadeMs = options.fadeMs ?? BUBBLE_FADE_MS;
  const agentNames = new Map(agents.map((agent) => [agent.agent_id, agent.name]));
  const combined: Array<{ event: DomainEvent; isPreview: boolean }> = [
    ...events.map((event) => ({ event, isPreview: false })),
    ...(options.previewEvents ?? []).map((event) => ({ event, isPreview: true })),
  ];

  // Keep only the latest visible speech per speaker.
  const latestBySpeaker = new Map<string, { event: DomainEvent; isPreview: boolean; text: string }>();

  for (const entry of combined) {
    const { event } = entry;
    const speech = event.payload.public_speech as import('../../../api/simulation').PublicSpeech | undefined;
    if (event.type !== 'MessageDelivered' && !speech) continue;
    const fromAgentId = speech?.speaker_agent_id ?? (typeof event.payload.from_agent_id === 'string' ? event.payload.from_agent_id : '');
    if (!fromAgentId || (options.inView && !options.inView.has(fromAgentId))) continue;
    const text = normalizeBubbleText(speech?.message ?? event.payload.message);
    if (!text) continue;

    const startedAtMs = event.sim_time_ms;
    const expiresAtMs = startedAtMs + (event.payload.public_speech ? 10_000 : durationMs);
    if (displayTimeMs < startedAtMs || displayTimeMs >= expiresAtMs) {
      continue;
    }

    const existing = latestBySpeaker.get(fromAgentId);
    if (!existing
      || event.sim_time_ms > existing.event.sim_time_ms
      || (event.sim_time_ms === existing.event.sim_time_ms && event.seq > existing.event.seq)) {
      latestBySpeaker.set(fromAgentId, { ...entry, text });
    }
  }

  const bubbles: SpeechBubbleModel[] = [];
  for (const [agentId, { event, isPreview, text }] of latestBySpeaker.entries()) {
    const startedAtMs = event.sim_time_ms;
    const expiresAtMs = startedAtMs + (event.payload.public_speech ? 10_000 : durationMs);
    const remainingMs = expiresAtMs - displayTimeMs;
    const opacity = remainingMs >= fadeMs ? 1 : Math.max(0, Math.min(1, remainingMs / fadeMs));
    const toAgentId = typeof event.payload.to_agent_id === 'string' ? event.payload.to_agent_id : null;
    const emoji = sanitizeDisplayEmoji(
      typeof event.payload.emoji === 'string' ? event.payload.emoji : null,
    );

    bubbles.push({
      id: `${agentId}:${event.event_id}`,
      eventId: event.event_id,
      isPublic: !!event.payload.public_speech,
      agentId,
      speakerName: (event.payload.public_speech ? '【公开】' : '') + (agentNames.get(agentId) ?? agentId),
      toAgentId,
      text,
      emoji,
      startedAtMs,
      expiresAtMs,
      opacity,
      isPreview,
    });
  }

  const maxBubbles = options.maxBubbles;
  const selectedId = options.selectedAgentId;
  if (typeof maxBubbles === 'number' && maxBubbles > 0 && bubbles.length > maxBubbles) {
    bubbles.sort((a, b) =>
      ((b.agentId === selectedId ? 1 : 0) - (a.agentId === selectedId ? 1 : 0))
      || (Number(b.isPublic) - Number(a.isPublic))
      || (b.startedAtMs - a.startedAtMs)
      || a.agentId.localeCompare(b.agentId),
    );
    bubbles.length = maxBubbles;
  }

  return bubbles.sort((a, b) => a.startedAtMs - b.startedAtMs || a.agentId.localeCompare(b.agentId));
}

export function isBubblePreviewAvailable(isDev: boolean, search: string): boolean {
  if (isDev) return true;
  try {
    return new URLSearchParams(search).get('previewBubbles') === '1';
  } catch {
    return false;
  }
}

export interface PreviewDialogueBundle {
  events: DomainEvent[];
  emojiOverrides: Map<string, string>;
  activityOverrides: Map<string, string>;
}

/**
 * Generates strictly local, read-only sample MessageDelivered events for Stage 2
 * CSS styling and /browser acceptance testing without touching the backend.
 */
export function buildPreviewDialogueEvents(
  run: RunState,
  anchorSimTimeMs: number,
): PreviewDialogueBundle {
  const agents = run.agents;
  const emojiOverrides = new Map<string, string>();
  const activityOverrides = new Map<string, string>();
  if (agents.length === 0) return { events: [], emojiOverrides, activityOverrides };

  // Prefer the closest pair of agents so multi-bubble anti-overlap is clearly visible.
  let first = agents[0];
  let second = agents[1];
  if (agents.length >= 2) {
    let bestDist = Number.POSITIVE_INFINITY;
    for (let i = 0; i < agents.length; i += 1) {
      const a = agents[i];
      if (!a.position) continue;
      for (let j = i + 1; j < agents.length; j += 1) {
        const b = agents[j];
        if (!b.position) continue;
        const d = Math.hypot(a.position.x - b.position.x, a.position.y - b.position.y);
        if (d < bestDist) {
          bestDist = d;
          first = a;
          second = b;
        }
      }
    }
  }
  const third = agents.find((a) => a.agent_id !== first.agent_id && a.agent_id !== second?.agent_id);
  const fourth = agents.find(
    (a) => a.agent_id !== first.agent_id && a.agent_id !== second?.agent_id && a.agent_id !== third?.agent_id,
  );
  const selected = [first, second, third].filter((a): a is AgentSummary => Boolean(a));

  const samples: Array<{ message: string; emoji: string; activity: string; offsetMs: number }> = [
    {
      message: '社团读书会改到图书馆阅览大厅了，我们顺路一起过去吧！',
      emoji: '📚',
      activity: '在图书馆阅览大厅整理读书会提纲',
      offsetMs: 0,
    },
    {
      message: '好的！纯文本防注入自检：<script>alert("xss")</script> & <b>安全</b>',
      emoji: '☕',
      activity: '在咖啡角小憩并核对日程 <img src=x onerror=alert(1)>',
      offsetMs: 120,
    },
    {
      message: '刚才路过中心广场看到公告牌更新了，大家都在往这边集合。',
      emoji: '💬',
      activity: '在中心广场查看社团活动公告',
      offsetMs: 240,
    },
  ];

  const baseSeq = run.last_seq + 10_000;
  const events: DomainEvent[] = [];
  selected.forEach((speaker, idx) => {
    const sample = samples[idx];
    const target = selected[(idx + 1) % selected.length] ?? speaker;
    emojiOverrides.set(speaker.agent_id, sample.emoji);
    activityOverrides.set(speaker.agent_id, sample.activity);
    events.push({
      event_id: `preview-msg-${run.run_id}-${speaker.agent_id}-${Math.floor(anchorSimTimeMs)}`,
      run_id: run.run_id,
      seq: baseSeq + idx + 1,
      type: 'MessageDelivered',
      schema_version: 1,
      sim_time_ms: Math.max(0,anchorSimTimeMs - sample.offsetMs),
      occurred_at: new Date().toISOString(),
      correlation_id: 'preview-bubbles',
      causation_id: 'preview-bubbles',
      payload: {
        conversation_id: `preview-conv-${Math.floor(anchorSimTimeMs)}`,
        turn: idx + 1,
        from_agent_id: speaker.agent_id,
        to_agent_id: target.agent_id,
        message: sample.message,
        end_conversation: false,
        location_id: speaker.location_id,
        arena_id: speaker.arena_id ?? null,
        emoji: sample.emoji,
      },
    });
  });

  // Fourth agent showcases an activity-only overhead indicator (no emoji) + plain-text anti-XSS check.
  if (fourth) {
    activityOverrides.set(fourth.agent_id, '正在静谧研习间复习高数 <b>纯文本</b>');
  }

  return { events, emojiOverrides, activityOverrides };
}
