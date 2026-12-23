import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { AgentSummary, DomainEvent, RunState } from '../src/api/simulation.ts';
import {
  BUBBLE_DEFAULT_DURATION_MS,
  buildPreviewDialogueEvents,
  extractSpeechBubbles,
  indexDialogueEvents,
  isBubblePreviewAvailable,
  MAX_CONCURRENT_BUBBLES,
  normalizeBubbleText,
} from '../src/features/workbench/map/bubble-state.ts';

function makeAgent(id: string, name: string, x: number, y: number): AgentSummary {
  return {
    agent_id: id,
    name,
    location_id: 'library-desk-1',
    location_name: '图书馆靠窗书桌',
    position: { x, y },
    current_goal: null,
    action: null,
    plan_version: 1,
    last_decision: null,
    decision_status: null,
    sprite_key: 'student-1',
  };
}

function makeMessageEvent(
  seq: number,
  from: string,
  to: string,
  message: string,
  simTimeMs: number,
  emoji?: string,
): DomainEvent {
  return {
    event_id: `evt-${seq}`,
    run_id: 'run-v3',
    seq,
    type: 'MessageDelivered',
    schema_version: 1,
    sim_time_ms: simTimeMs,
    occurred_at: '2026-11-28T00:00:00Z',
    correlation_id: 'corr-1',
    causation_id: 'cmd-1',
    payload: {
      conversation_id: 'conv-1',
      turn: 1,
      from_agent_id: from,
      to_agent_id: to,
      message,
      end_conversation: false,
      emoji: emoji ?? null,
    },
  };
}

test('extractSpeechBubbles tracks sim display time, replaces older message per speaker, and freezes when clock pauses', () => {
  const agents = [makeAgent('a1', '陈宇', 100, 100), makeAgent('a2', '林夏', 132, 100)];
  const events: DomainEvent[] = [
    makeMessageEvent(1, 'a1', 'a2', '第一句话', 10_000, '💬'),
    makeMessageEvent(2, 'a1', 'a2', '更新后的第二句话', 11_000, '📚'),
    makeMessageEvent(3, 'a2', 'a1', '收到，我们走吧', 11_200, '☕'),
  ];

  // Immediately after seq 2 & 3, speaker a1 only shows the newer message.
  const active = extractSpeechBubbles(events, agents, 12_000);
  assert.equal(active.length, 2);
  assert.equal(active.find((b) => b.agentId === 'a1')?.text, '更新后的第二句话');
  assert.equal(active.find((b) => b.agentId === 'a1')?.opacity, 1);

  // While paused (displayTimeMs frozen at 15_200), bubbles remain frozen at partial fade and never expire.
  const fading = extractSpeechBubbles(events, agents, 15_200);
  const a1Fading = fading.find((b) => b.agentId === 'a1');
  assert.ok(a1Fading);
  assert.ok(a1Fading.opacity > 0 && a1Fading.opacity < 1);
  assert.deepEqual(extractSpeechBubbles(events, agents, 15_200), fading);

  // Once displayTimeMs advances past duration, bubble disappears.
  const afterExpire = extractSpeechBubbles(events, agents, 11_000 + BUBBLE_DEFAULT_DURATION_MS);
  assert.equal(afterExpire.find((b) => b.agentId === 'a1'), undefined);
  assert.ok(afterExpire.find((b) => b.agentId === 'a2'));
});

test('bubble text normalization keeps raw XSS payloads as plain text and truncates safely', () => {
  const payload = '  <script>alert("xss")</script>\r\n<img src=x onerror=alert(1)>  ';
  const normalized = normalizeBubbleText(payload);
  assert.equal(normalized, '<script>alert("xss")</script>\n<img src=x onerror=alert(1)>');

  const longText = '测'.repeat(200);
  const truncated = normalizeBubbleText(longText);
  assert.equal(truncated.length, 160);
  assert.ok(truncated.endsWith('…'));
});

test('preview bubble helper only unlocks in DEV or with ?previewBubbles=1 and emits valid MessageDelivered events', () => {
  assert.equal(isBubblePreviewAvailable(true, ''), true);
  assert.equal(isBubblePreviewAvailable(false, ''), false);
  assert.equal(isBubblePreviewAvailable(false, '?foo=bar'), false);
  assert.equal(isBubblePreviewAvailable(false, '?previewBubbles=1'), true);

  const run: RunState = {
    run_id: 'run-v3',
    experiment_id: 'exp-1',
    name: 'v3 测试',
    status: 'PAUSED',
    sim_time_ms: 8_000,
    last_seq: 12,
    map_id: 'campus-grid-v1',
    run_epoch: 1,
    sim_speed: 1,
    sampled_at: '2026-11-28T00:00:00Z',
    recovery_reason: null,
    routes: [],
    locations: [],
    rule_status: { mode: 'rule', status: 'ok', failed_jobs: 0, message: null },
    agents: [
      makeAgent('a1', '陈宇', 784, 400),
      makeAgent('a2', '林夏', 816, 400),
      makeAgent('a3', '周宁', 1200, 320),
    ],
  };

  const preview = buildPreviewDialogueEvents(run, 8_000);
  assert.equal(preview.events.length, 3);
  assert.ok(preview.events.every((evt) => evt.type === 'MessageDelivered'));
  assert.ok(preview.events.some((evt) => String(evt.payload.message).includes('<script>')));
  assert.equal(preview.emojiOverrides.size, 3);

  const extracted = extractSpeechBubbles([], run.agents, 8_000, { previewEvents: preview.events });
  assert.equal(extracted.length, 3);
  assert.ok(extracted.every((bubble) => bubble.isPreview));
});

test('indexDialogueEvents filters recent dialogues and extractSpeechBubbles caps concurrent bubbles prioritizing selected + newest', () => {
  const agents = Array.from({ length: 6 }, (_, i) => makeAgent(`a${i + 1}`, `角色${i + 1}`, 100 + i * 20, 100));
  const noise: DomainEvent[] = Array.from({ length: 200 }, (_, i) => ({
    event_id: `noise-${i + 1}`,
    run_id: 'run-v3',
    seq: i + 1,
    type: 'AgentArrived',
    schema_version: 1,
    sim_time_ms: i * 10,
    occurred_at: '2026-12-14T00:00:00Z',
    correlation_id: 'c',
    causation_id: 'c',
    payload: { agent_id: 'a1' },
  }));
  const dialogues = [
    makeMessageEvent(201, 'a1', 'a2', '最早发言（选中角色）', 10_000),
    makeMessageEvent(202, 'a2', 'a1', '第二句', 10_100),
    makeMessageEvent(203, 'a3', 'a4', '第三句', 10_200),
    makeMessageEvent(204, 'a4', 'a3', '第四句', 10_300),
    makeMessageEvent(205, 'a5', 'a6', '第五句', 10_400),
    makeMessageEvent(206, 'a6', 'a5', '第六句最新', 10_500),
  ];
  const indexed = indexDialogueEvents([...noise, ...dialogues], 80);
  assert.equal(indexed.length, 6);

  const capped = extractSpeechBubbles(indexed, agents, 11_000, {
    selectedAgentId: 'a1',
    maxBubbles: 4,
  });
  assert.equal(MAX_CONCURRENT_BUBBLES,8);
  assert.equal(extractSpeechBubbles(indexed,agents,11000,{inView:new Set(['a2'])})[0].agentId,'a2');
  assert.equal(extractSpeechBubbles(indexed,agents,9999).length,0);
  assert.equal(capped.length, 4);
  const keptIds = new Set(capped.map((b) => b.agentId));
  assert.deepEqual(keptIds, new Set(['a1', 'a4', 'a5', 'a6']));
});


test('public speech uses an exact 10s window, with selection before public before recency', () => {
  const agents = ['a','b','c'].map(id=>makeAgent(id, id, 30, 40));
  const speech: DomainEvent = {
    ...makeMessageEvent(1,'a','b','',1000),
    type:'DecisionRecorded',
    payload:{public_speech:{speaker_agent_id:'a', message:'开场'}},
  };
  const events = [speech, makeMessageEvent(2,'b','c','较新',8500), makeMessageEvent(3,'c','b','未来',9500)];
  const first = (t:number, selectedAgentId?:string) =>
    extractSpeechBubbles(events,agents,t,{maxBubbles:1, selectedAgentId})[0];
  assert.equal(first(999),undefined);
  assert.equal(first(9000,'c').agentId,'a');
  assert.equal(first(9000,'b').agentId,'b');
  assert.equal(first(10999).isPublic,true);
  assert.equal(first(11000).agentId,'c');
  assert.equal(first(14000),undefined);
});

test('extractSpeechBubbles strips dialogue prose mistakenly stored in legacy emoji fields', () => {
  const agents = [makeAgent('a1', '李沐', 100, 100), makeAgent('a2', '王悦', 120, 100)];
  const events = [
    makeMessageEvent(1, 'a1', 'a2', '晚上七点咖啡角见！', 5000, '晚上七点咖啡角见'),
    makeMessageEvent(2, 'a2', 'a1', '好呀！', 5100, '☕好呀'),
  ];
  const bubbles = extractSpeechBubbles(events, agents, 5200);
  assert.equal(bubbles.find((b) => b.agentId === 'a1')?.emoji, null);
  assert.equal(bubbles.find((b) => b.agentId === 'a2')?.emoji, '☕');
});
