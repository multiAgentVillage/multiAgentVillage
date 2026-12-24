/**
 * Framework-agnostic, extensible per-event-type replay state projector.
 * Mirrors backend `app/domain/replay_projector.py` so Stage 6-10 events can
 * register handlers cleanly without rewriting the playback engine.
 */
import { campusTime } from '../campus-time.ts';
import type { WorldObject } from '../../world-objects/types.ts';
import { objectEvents, projectObject } from '../../world-objects/replay.ts';
import type { MapPublicView } from '../../../api/maps.ts';
import type {
  AgentScheduleItem,
  AgentSummary,
  Decision,
  DomainEvent,
  JsonValue,
  LocationNoteView,
  LocationView,
  MoveAction,
  MoveSegment,
  Position,
  ReplayMeta,
  RunState,
  RunStatus,
} from '../../../api/simulation.ts';
import { movePosition } from '../map-motion.ts';
import { sanitizeDisplayEmoji } from '../map/overlay-helpers.ts';

export const REPLAY_KEYFRAME_STRIDE = 250;
export const REPLAY_FULL_CLIENT_EVENT_LIMIT = 20_000;
const CONVERSATION_REPLY_GRACE_MS = 25_000;
const MAX_LOCATION_NOTES = 20;

interface ActiveConversationTrack {
  conversationId: string | null;
  partnerAgentId: string;
  ended: boolean;
  lockedUntilMs: number;
}

interface ProjectedAgentMutable {
  agent: AgentSummary;
  schedule?: AgentScheduleItem[];
  activeActionType: 'MOVE' | 'TALK' | 'WAIT' | 'JOIN_ACTIVITY' | null;
  activeActionId: string | null;
  participationEnd?: number;
  activeConversation: ActiveConversationTrack | null;
}

export interface MutableReplayState {
  status: RunStatus;
  simTimeMs: number;
  runEpoch: number;
  lastSeq: number;
  recoveryReason: string | null;
  agents: Map<string, ProjectedAgentMutable>;
  objects: Map<string, WorldObject>;
  locations: Map<string, LocationView>;
  activities: NonNullable<RunState['activities']>;
}

export type ReplayEventHandler = (state: MutableReplayState, event: DomainEvent) => void;

export interface ReplayProjectedFrame {
  run: RunState;
  visibleEvents: DomainEvent[];
  timeMs: number;
  seq: number;
}

function asString(value: JsonValue | undefined): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null;
}

function asNumber(value: JsonValue | undefined): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function asPosition(value: JsonValue | undefined): Position | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const x = value.x;
  const y = value.y;
  if (typeof x !== 'number' || typeof y !== 'number') return null;
  const pos: Position = { x, y };
  if (typeof value.tile_x === 'number') pos.tile_x = value.tile_x;
  if (typeof value.tile_y === 'number') pos.tile_y = value.tile_y;
  if (typeof value.arena_id === 'string' || value.arena_id === null) {
    pos.arena_id = value.arena_id;
  }
  return pos;
}

function asSegments(value: JsonValue | undefined): MoveSegment[] {
  if (!Array.isArray(value)) return [];
  const out: MoveSegment[] = [];
  for (const raw of value) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue;
    const routeId = typeof raw.route_id === 'string' ? raw.route_id : '';
    const durationMs = typeof raw.duration_ms === 'number' ? raw.duration_ms : 1;
    const rawPath = Array.isArray(raw.path) ? raw.path : [];
    const path: Position[] = [];
    for (const pt of rawPath) {
      const parsed = asPosition(pt);
      if (parsed) path.push(parsed);
    }
    if (path.length > 0) {
      out.push({ route_id: routeId, path, duration_ms: durationMs });
    }
  }
  return out;
}

function cloneAgentMutable(src: ProjectedAgentMutable): ProjectedAgentMutable {
  return {
    agent: {
      ...src.agent,
      position: src.agent.position ? { ...src.agent.position } : null,
      action: src.agent.action
        ? {
            ...src.agent.action,
            segments: src.agent.action.segments,
          }
        : null,
      last_decision: src.agent.last_decision ? { ...src.agent.last_decision } : null,
    },
    schedule: src.schedule?.slice(),
    activeActionType: src.activeActionType,
    activeActionId: src.activeActionId,
    participationEnd: src.participationEnd,
    activeConversation: src.activeConversation ? { ...src.activeConversation } : null,
  };
}

function cloneLocationView(src: LocationView): LocationView {
  return {
    ...src,
    position: src.position ? { ...src.position } : null,
    notes: src.notes ? src.notes.map((n) => ({ ...n })) : [],
  };
}

export function cloneMutableReplayState(src: MutableReplayState): MutableReplayState {
  const agents = new Map<string, ProjectedAgentMutable>();
  for (const [id, entry] of src.agents.entries()) {
    agents.set(id, cloneAgentMutable(entry));
  }
  const locations = new Map<string, LocationView>();
  for (const [id, loc] of src.locations.entries()) {
    locations.set(id, cloneLocationView(loc));
  }
  return {
    objects: new Map(src.objects),
    status: src.status,
    simTimeMs: src.simTimeMs,
    runEpoch: src.runEpoch,
    lastSeq: src.lastSeq,
    recoveryReason: src.recoveryReason,
    agents,
    locations,
    activities: src.activities.map((act) => ({ ...act })),
  };
}

export function mutableStateFromRunView(run: RunState): MutableReplayState {
  const agents = new Map<string, ProjectedAgentMutable>();
  for (const agent of run.agents) {
    agents.set(agent.agent_id, {
      agent: {
        ...agent,
        position: agent.position ? { ...agent.position } : null,
        action: agent.action ? { ...agent.action } : null,
        last_decision: agent.last_decision ? { ...agent.last_decision } : null,
      },
      schedule: run.replay_schedules?.[agent.agent_id]?.slice(),
      activeActionType: agent.action ? 'MOVE' : null,
      activeActionId: agent.action?.action_id ?? null,
      activeConversation: agent.chatting_with
        ? {
            conversationId: null,
            partnerAgentId: agent.chatting_with,
            ended: false,
            lockedUntilMs: run.sim_time_ms + CONVERSATION_REPLY_GRACE_MS,
          }
        : null,
    });
  }
  const locations = new Map<string, LocationView>();
  for (const loc of run.locations) {
    locations.set(loc.location_id, cloneLocationView(loc));
  }
  return {
    objects: new Map((run.world_objects ?? []).map(o => [o.object_id, o] as const)),
    status: run.status,
    simTimeMs: run.sim_time_ms,
    runEpoch: run.run_epoch,
    lastSeq: run.last_seq,
    recoveryReason: run.recovery_reason,
    agents,
    locations,
    activities: (run.activities ?? []).map((act) => ({ ...act })),
  };
}

function clearAction(entry: ProjectedAgentMutable): void {
  entry.agent.activity_id = null;
  entry.agent.activity_role = null;
  entry.participationEnd = undefined;
  entry.agent.is_sleeping = false;
  entry.agent.expected_wake_at_sim_time_ms = null;
  entry.agent.activity_kind = null;
  entry.activeActionType = null;
  entry.activeActionId = null;
  entry.agent.action = null;
  entry.agent.emoji = null;
  entry.agent.activity_description = null;
}

function releaseConversation(
  state: MutableReplayState,
  agentId: string | null,
  partnerId: string | null,
  convId: string | null,
): void {
  for (const id of [agentId, partnerId]) {
    if (!id) continue;
    const entry = state.agents.get(id);
    if (!entry) continue;
    if (
      convId === null
      || entry.activeConversation === null
      || entry.activeConversation.conversationId === convId
    ) {
      entry.activeConversation = null;
      entry.agent.chatting_with = null;
    }
  }
}

function appendLocationNote(
  state: MutableReplayState,
  locationId: string | null,
  authorId: string,
  noteText: string | null,
  event: DomainEvent,
  explicitNoteId: string | null = null,
): void {
  if (!locationId || !noteText || !noteText.trim()) return;
  const loc = state.locations.get(locationId);
  if (!loc) return;
  const noteId = explicitNoteId && explicitNoteId.trim()
    ? explicitNoteId.trim()
    : `replay-note-${event.event_id}`;
  const notes: LocationNoteView[] = loc.notes ? [...loc.notes] : [];
  if (notes.some((item) => item.note_id === noteId)) return;
  notes.push({
    note_id: noteId,
    author_agent_id: authorId,
    text: noteText,
    sim_time_ms: event.sim_time_ms,
  });
  loc.notes = notes.slice(-MAX_LOCATION_NOTES);
}

function isRunStatus(value: string | null): value is RunStatus {
  return value === 'DRAFT'
    || value === 'READY'
    || value === 'RUNNING'
    || value === 'PAUSED'
    || value === 'FINISHED'
    || value === 'FAILED';
}

export class ReplayProjectorRegistry {
  private handlers = new Map<string, ReplayEventHandler>();

  register(eventType: string, handler: ReplayEventHandler): this {
    this.handlers.set(eventType, handler);
    return this;
  }

  hasHandler(eventType: string): boolean {
    return this.handlers.has(eventType);
  }

  clone(): ReplayProjectorRegistry {
    const copy = new ReplayProjectorRegistry();
    for (const [k, v] of this.handlers.entries()) {
      copy.handlers.set(k, v);
    }
    return copy;
  }

  apply(state: MutableReplayState, event: DomainEvent): void {
    state.lastSeq = Math.max(state.lastSeq, event.seq);
    state.simTimeMs = Math.max(state.simTimeMs, event.sim_time_ms);
    const activity = state.activities.find(a => a.activity_id === event.payload.activity_id);
    if (activity) {
      const facts = event.payload.activity_state as Record<string, number> | undefined;
      if (facts) {
        activity.first_started_at_ms = facts.first_started_at_ms ?? null;
        activity.speech_count = facts.speech_count ?? 0;
      }
      if (typeof event.payload.participant_count === 'number') activity.participant_count = event.payload.participant_count;
    }
    const handler = this.handlers.get(event.type);
    if (handler) {
      handler(state, event);
    }
  }
}

export function createDefaultReplayProjector(): ReplayProjectorRegistry {
  const registry = new ReplayProjectorRegistry();

  registry.register('ConfigValidated', (state, event) => {
    const next = asString(event.payload.status);
    state.status = isRunStatus(next) ? next : 'READY';
  });

  registry.register('RunStarted', (state, event) => {
    const next = asString(event.payload.status);
    state.status = isRunStatus(next) ? next : 'RUNNING';
    const epoch = asNumber(event.payload.run_epoch);
    if (epoch !== null) state.runEpoch = epoch;
    state.recoveryReason = null;
  });

  registry.register('RunPaused', (state, event) => {
    const next = asString(event.payload.status);
    state.status = isRunStatus(next) ? next : 'PAUSED';
    const epoch = asNumber(event.payload.run_epoch);
    if (epoch !== null) state.runEpoch = epoch;
    if (event.payload.reason === 'restart_recovery') {
      state.recoveryReason = 'restart_recovery';
    }
  });

  registry.register('RunResumed', (state, event) => {
    const next = asString(event.payload.status);
    state.status = isRunStatus(next) ? next : 'RUNNING';
    const epoch = asNumber(event.payload.run_epoch);
    if (epoch !== null) state.runEpoch = epoch;
    state.recoveryReason = null;
  });

  registry.register('RunStopped', (state, event) => {
    const next = asString(event.payload.status);
    state.status = isRunStatus(next) ? next : 'FINISHED';
    const epoch = asNumber(event.payload.run_epoch);
    if (epoch !== null) state.runEpoch = epoch;
    for (const entry of state.agents.values()) {
      entry.activeConversation = null;
      entry.agent.chatting_with = null;
    }
  });

  registry.register('DecisionRecorded', (state, event) => {
    const agentId = asString(event.payload.agent_id);
    if (!agentId) return;
    const entry = state.agents.get(agentId);
    if (!entry) return;
    const source = event.payload.source === 'human' ? 'human' : event.payload.source === 'model' ? 'model' : 'rule';
    const rawAction = asString(event.payload.action);
    const action: Decision['action'] = (
      rawAction === 'MOVE' || rawAction === 'TALK' || rawAction === 'WAIT' || rawAction === 'JOIN_ACTIVITY'
      || rawAction === 'PICK_UP' || rawAction === 'PLACE'
    ) ? rawAction : 'WAIT';
    const memoryRefs = Array.isArray(event.payload.memory_refs)
      ? event.payload.memory_refs.filter((v): v is string => typeof v === 'string')
      : [];
    const decision: Decision = {
      source,
      action,
      target: asString(event.payload.target),
      summary: typeof event.payload.summary === 'string' ? event.payload.summary : '',
      memory_refs: memoryRefs,
    };
    if ('emoji' in event.payload) decision.emoji = asString(event.payload.emoji);
    if ('activity_description' in event.payload) {
      decision.activity_description = asString(event.payload.activity_description);
    }
    if ('message' in event.payload) decision.message = asString(event.payload.message);
    entry.agent.last_decision = decision;
    const delta = event.payload.schedule_delta;
    if (delta && typeof delta === 'object' && !Array.isArray(delta)) {
      entry.agent.decision_status = { status: 'idle', source, summary: decision.summary, error_code: null };
      const pending = new Map(entry.schedule?.map(item => [item.schedule_id, item]));
      if (Array.isArray(delta.remove)) {
        for (const id of delta.remove) if (typeof id === 'string') pending.delete(id);
      }
      if (Array.isArray(delta.upsert)) {
        for (const raw of delta.upsert) {
          if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue;
          const id = asString(raw.schedule_id);
          const target = asString(raw.target_location_id);
          const at = asNumber(raw.at_sim_time_ms);
          if (id && target && at !== null) pending.set(id, {
            schedule_id: id, at_sim_time_ms: at, target_location_id: target,
            target_location_name: state.locations.get(target)?.name,
            description: asString(raw.description) ?? '',
            priority: raw.priority === 'high' || raw.priority === 'low' ? raw.priority : 'normal',
            source: raw.source === 'plan' || raw.source === 'adjusted' ? raw.source : 'initial',
          });
        }
      }
      entry.schedule = [...pending.values()].sort((a, b) => a.at_sim_time_ms - b.at_sim_time_ms
        || (a.schedule_id < b.schedule_id ? -1 : a.schedule_id > b.schedule_id ? 1 : 0));
    }
    if (typeof event.payload.plan_version === 'number') {
      entry.agent.plan_version = event.payload.plan_version;
    } else if (source === 'human' || action !== 'MOVE' || decision.target !== entry.agent.action?.to_location_id) {
      entry.agent.plan_version += 1;
    }

    const noteText = asString(event.payload.location_note);
    if (noteText) {
      const noteLoc = asString(event.payload.location_note_location_id) ?? entry.agent.location_id;
      appendLocationNote(
        state,
        noteLoc,
        agentId,
        noteText,
        event,
        asString(event.payload.location_note_id),
      );
    }
  });

  registry.register('ActionStarted', (state, event) => {
    const agentId = asString(event.payload.agent_id);
    if (!agentId) return;
    const entry = state.agents.get(agentId);
    if (!entry) return;
    const rawType = asString(event.payload.type) ?? 'MOVE';
    const actionId = asString(event.payload.action_id);
    const startedAtMs = asNumber(event.payload.started_at_ms) ?? event.sim_time_ms;
    const endsAtMs = asNumber(event.payload.ends_at_ms) ?? startedAtMs;

    if (rawType === 'MOVE') {
      const fromLoc = asString(event.payload.from_location_id) ?? entry.agent.location_id;
      const toLoc = asString(event.payload.to_location_id);
      const moveAction: MoveAction = {
        action_id: actionId ?? `move-${event.seq}`,
        type: 'MOVE',
        from_location_id: fromLoc,
        to_location_id: toLoc,
        segments: asSegments(event.payload.segments),
        started_at_ms: startedAtMs,
        ends_at_ms: endsAtMs,
        replaces_action_id: asString(event.payload.replaces_action_id),
      };
      entry.activeActionType = 'MOVE';
      entry.activeActionId = moveAction.action_id;
      entry.agent.action = moveAction;
      entry.agent.emoji = asString(event.payload.emoji);
      entry.agent.activity_description = null;
      return;
    }

    if (rawType === 'TALK') {
      const targetId = asString(event.payload.target_agent_id);
      const convId = asString(event.payload.conversation_id);
      const ended = event.payload.end_conversation === true;
      const lockedUntilMs = asNumber(event.payload.locked_until_ms)
        ?? (ended ? endsAtMs : endsAtMs + CONVERSATION_REPLY_GRACE_MS);
      entry.activeActionType = 'TALK';
      entry.activeActionId = actionId;
      entry.agent.action = null;
      entry.agent.emoji = sanitizeDisplayEmoji(asString(event.payload.emoji)) ?? '💬';
      entry.agent.activity_description = null;
      if (targetId) {
        entry.activeConversation = {
          conversationId: convId,
          partnerAgentId: targetId,
          ended,
          lockedUntilMs,
        };
        entry.agent.chatting_with = targetId;
        const targetEntry = state.agents.get(targetId);
        if (targetEntry) {
          targetEntry.activeConversation = {
            conversationId: convId,
            partnerAgentId: agentId,
            ended,
            lockedUntilMs,
          };
          targetEntry.agent.chatting_with = agentId;
        }
      }
      return;
    }

    const actionKind = rawType === 'JOIN_ACTIVITY' ? 'JOIN_ACTIVITY' : 'WAIT';
    if (actionKind === 'JOIN_ACTIVITY') {
      entry.agent.activity_id = asString(event.payload.activity_id);
      entry.agent.activity_role = event.payload.activity_role === 'host' ? 'host'
        : event.payload.activity_role === 'participant' ? 'participant' : null;
      entry.participationEnd = endsAtMs;
    }
    entry.agent.activity_kind = actionKind === 'WAIT' ? asString(event.payload.activity_kind) ?? 'other' : null;
    entry.agent.is_sleeping = entry.agent.activity_kind === 'sleep';
    entry.agent.expected_wake_at_sim_time_ms = entry.agent.is_sleeping ? endsAtMs : null;
    entry.activeActionType = actionKind;
    entry.activeActionId = actionId;
    entry.agent.action = null;
    entry.agent.emoji = asString(event.payload.emoji);
    entry.agent.activity_description = asString(event.payload.description);
    const arenaId = asString(event.payload.arena_id);
    if (arenaId) entry.agent.arena_id = arenaId;
    const locationId = asString(event.payload.location_id) ?? entry.agent.location_id;
    appendLocationNote(
      state,
      locationId,
      agentId,
      asString(event.payload.location_note),
      event,
      asString(event.payload.location_note_id),
    );
  });

  registry.register('AgentArrived', (state, event) => {
    const agentId = asString(event.payload.agent_id);
    if (!agentId) return;
    const entry = state.agents.get(agentId);
    if (!entry) return;
    const locId = asString(event.payload.location_id);
    if (entry.schedule && event.payload.schedule_id) {
      entry.schedule = entry.schedule.filter(s => s.schedule_id !== event.payload.schedule_id);
    }
    const destLoc = locId ? state.locations.get(locId) : undefined;
    if (entry.agent.action) {
      const arrivedPos = movePosition(entry.agent.action, event.sim_time_ms);
      if (arrivedPos) {
        entry.agent.position = { ...arrivedPos };
      }
    }
    if (destLoc) {
      entry.agent.location_id = destLoc.location_id;
      entry.agent.location_name = destLoc.name;
      if (destLoc.arena_id !== undefined) entry.agent.arena_id = destLoc.arena_id;
      if (!entry.agent.position && destLoc.position) {
        entry.agent.position = { ...destLoc.position };
      }
    } else if (locId) {
      entry.agent.location_id = locId;
    } else if (event.payload.location_id === null) {
      entry.agent.location_id = null;
      entry.agent.location_name = null;
      entry.agent.arena_id = asString(event.payload.arena_id);
    }
    clearAction(entry);
  });

  registry.register('ActionCompleted', (state, event) => {
    const agentId = asString(event.payload.agent_id);
    if (!agentId) return;
    const entry = state.agents.get(agentId);
    if (!entry) return;
    if (event.payload.type === 'TALK' && event.payload.conversation_ended === true) {
      releaseConversation(
        state,
        agentId,
        asString(event.payload.partner_agent_id),
        asString(event.payload.conversation_id),
      );
    }
    const eventActionId = asString(event.payload.action_id);
    if (eventActionId === null || entry.activeActionId === eventActionId) {
      clearAction(entry);
    }
  });

  registry.register('ActionInterrupted', (state, event) => {
    const agentId = asString(event.payload.agent_id);
    if (!agentId) return;
    const entry = state.agents.get(agentId);
    if (!entry) return;
    const reason = asString(event.payload.reason);
    if (typeof event.payload.plan_version === "number") entry.agent.plan_version = event.payload.plan_version;
    if (reason === 'conversation_partner_left' || reason === 'conversation_timeout' || reason === 'conversation_failed') {
      releaseConversation(
        state,
        agentId,
        asString(event.payload.partner_agent_id),
        asString(event.payload.conversation_id),
      );
      return;
    }
    const pos = asPosition(event.payload.position);
    if (pos) {
      entry.agent.position = { x: pos.x, y: pos.y };
      if (pos.arena_id !== undefined) entry.agent.arena_id = pos.arena_id;
    }
    if (reason === 'run_stopped' && entry.agent.action) {
      const action = entry.agent.action;
      if (event.sim_time_ms >= action.ends_at_ms) {
        const dest = action.to_location_id ? state.locations.get(action.to_location_id) : undefined;
        entry.agent.location_id = action.to_location_id;
        entry.agent.location_name = dest?.name ?? action.to_location_id;
      } else if (event.sim_time_ms > action.started_at_ms || action.replaces_action_id) {
        entry.agent.location_id = null;
        entry.agent.location_name = null;
      }
    }
    const eventActionId = asString(event.payload.action_id);
    if (eventActionId === null || entry.activeActionId === eventActionId) {
      clearAction(entry);
    }
  });

  registry.register('LocationClosed', (state, event) => {
    const locId = asString(event.payload.location_id);
    if (!locId) return;
    const loc = state.locations.get(locId);
    if (loc) loc.is_open = false;
  });

  registry.register('ActivityTimeChanged', (state, event) => {
    const actId = asString(event.payload.activity_id);
    if (!actId) return;
    const act = state.activities.find((item) => item.activity_id === actId);
    if (!act) return;
    const starts = asNumber(event.payload.starts_at_ms);
    const ends = asNumber(event.payload.ends_at_ms);
    if (starts !== null) act.starts_at_ms = starts;
    if (ends !== null) act.ends_at_ms = ends;
  });

  for (const kind of objectEvents) {
    registry.register(kind, (state, event) => projectObject(state.objects, event));
  }

  // Explicit no-op handlers for timeline/bubble/observation events.
  for (const noopType of [
    'NoticePublished',
    'MessageDelivered',
    'AgentObserved',
    'ActionRejected',
    'DecisionRequested',
  ]) {
    registry.register(noopType, () => {});
  }

  return registry;
}

export const DEFAULT_REPLAY_PROJECTOR = createDefaultReplayProjector();

function materializeRunState(
  template: RunState,
  state: MutableReplayState,
  targetTimeMs: number,
): RunState {
  const locations = template.locations.map((orig) => {
    const live = state.locations.get(orig.location_id);
    return live ? cloneLocationView(live) : orig;
  });
  const agents = template.agents.map((orig) => {
    const entry = state.agents.get(orig.agent_id);
    if (!entry) return orig;
    let position = entry.agent.position ? { ...entry.agent.position } : null;
    if (entry.agent.action) {
      const interpolated = movePosition(entry.agent.action, targetTimeMs);
      if (interpolated) position = interpolated;
    }
    const conv = entry.activeConversation;
    let chattingWith: string | null = null;
    if (conv) {
      if (entry.activeActionType === 'TALK' || targetTimeMs < conv.lockedUntilMs) {
        chattingWith = conv.partnerAgentId;
      }
    }
    return {
      ...entry.agent,
      ...(entry.participationEnd !== undefined && targetTimeMs >= entry.participationEnd
        ? { activity_id: null, activity_role: null } : {}),
      position,
      current_goal: entry.agent.action?.to_location_id ?? (entry.schedule ? entry.schedule[0]?.target_location_id ?? null : entry.agent.current_goal),
      chatting_with: chattingWith,
    };
  });

  return {
    ...template,
    world_objects: [...state.objects.values()].sort((a, b) => a.object_id.localeCompare(b.object_id)),
    status: state.status,
    ...(template.campus_clock ? {
      campus_time: campusTime(template.campus_clock, targetTimeMs),
      replay_schedules: Object.fromEntries([...state.agents].map(([id, a]) => [id, a.schedule?.slice() ?? []])),
    } : {}),
    sim_time_ms: targetTimeMs,
    last_seq: state.lastSeq,
    run_epoch: state.runEpoch,
    recovery_reason: state.recoveryReason,
    locations,
    agents,
    activities: state.activities.map(item => {
      const present = [...state.agents.values()].filter(a => a.agent.activity_id === item.activity_id
        && (a.participationEnd ?? 0) > targetTimeMs && targetTimeMs < item.ends_at_ms
        && item.starts_at_ms <= targetTimeMs).map(a => a.agent.agent_id).sort();
      const host = item.host_agent_id;
      const active = host && present.includes(host) ? host : null;
      let status = item.status;
      if (item.activity_type && status !== 'cancelled') {
        if (targetTimeMs >= item.ends_at_ms) status = host && item.first_started_at_ms == null ? 'not_held' : 'ended';
        else if (targetTimeMs < item.starts_at_ms) status = 'not_started';
        else if (!host) status = 'open';
        else status = active ? 'active' : item.first_started_at_ms == null ? 'waiting_host' : 'interrupted';
      }
      return { ...item, status, active_host_agent_id: active,
        listener_agent_ids: host && !active ? [] : present.filter(id => id !== host) };
    }),
  };
}

interface ReplayKeyframe {
  seq: number;
  eventIndex: number; // number of events applied (0-based slice end)
  state: MutableReplayState;
}

/**
 * Indexed event timeline with periodic in-memory keyframes for 0ms scrubbing
 * and O(1) inter-event 60fps playback projection.
 */
export class ReplayTimelineStore {
  readonly meta: ReplayMeta;
  readonly projector: ReplayProjectorRegistry;
  readonly keyframeStride: number;
  private events: DomainEvent[] = [];
  private dialogueEvents: DomainEvent[] = [];
  private keyframes: ReplayKeyframe[] = [];
  private tailState: MutableReplayState;
  private cachedSeq = -1;
  private cachedEventCount = -1;
  private cachedState: MutableReplayState | null = null;
  private cachedVisibleCount = -1;
  private cachedVisibleEvents: DomainEvent[] = [];
  private cachedDialogueSeq = -1;
  private cachedDialogueLimit = -1;
  private cachedDialogueEvents: DomainEvent[] = [];

  constructor(
    meta: ReplayMeta,
    options?: { projector?: ReplayProjectorRegistry; keyframeStride?: number },
  ) {
    this.meta = meta;
    this.projector = options?.projector ?? DEFAULT_REPLAY_PROJECTOR;
    this.keyframeStride = Math.max(1, options?.keyframeStride ?? REPLAY_KEYFRAME_STRIDE);
    const initial = mutableStateFromRunView(meta.initial_state);
    this.tailState = cloneMutableReplayState(initial);
    this.keyframes.push({ seq: 0, eventIndex: 0, state: initial });
  }

  get exceedsClientBudget(): boolean {
    return this.meta.total_seq > REPLAY_FULL_CLIENT_EVENT_LIMIT;
  }

  get loadedCount(): number {
    return this.events.length;
  }

  get loadedMaxSeq(): number {
    return this.events.length > 0 ? this.events[this.events.length - 1].seq : 0;
  }

  get loadedMaxTimeMs(): number {
    return this.events.length > 0 ? this.events[this.events.length - 1].sim_time_ms : 0;
  }

  get keyframeCount(): number {
    return this.keyframes.length;
  }

  allEvents(): DomainEvent[] {
    return this.events.slice();
  }

  appendEvents(incoming: readonly DomainEvent[]): number {
    if (incoming.length === 0) return 0;
    const sorted = [...incoming].sort((a, b) => a.seq - b.seq);
    let added = 0;
    for (const event of sorted) {
      if (event.seq <= this.loadedMaxSeq) continue;
      if (this.meta.total_seq > 0 && event.seq > this.meta.total_seq) continue;
      this.events.push(event);
      if (event.type === 'MessageDelivered' || Boolean(event.payload.public_speech)) {
        this.dialogueEvents.push(event);
      }
      this.projector.apply(this.tailState, event);
      added += 1;
      if (this.events.length % this.keyframeStride === 0) {
        this.keyframes.push({
          seq: event.seq,
          eventIndex: this.events.length,
          state: cloneMutableReplayState(this.tailState),
        });
      }
    }
    if (added > 0) {
      this.cachedSeq = -1;
      this.cachedEventCount = -1;
      this.cachedState = null;
      this.cachedVisibleCount = -1;
      this.cachedVisibleEvents = [];
      this.cachedDialogueSeq = -1;
      this.cachedDialogueLimit = -1;
      this.cachedDialogueEvents = [];
    }
    return added;
  }

  hasCoverageForTime(simTimeMs: number, fullyLoaded: boolean): boolean {
    if (this.exceedsClientBudget) return false;
    if (fullyLoaded) return true;
    return simTimeMs <= this.loadedMaxTimeMs;
  }

  /** Binary search the count of events whose sim_time_ms <= targetTimeMs. */
  private countEventsAtOrBefore(targetTimeMs: number): number {
    let lo = 0;
    let hi = this.events.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (this.events[mid].sim_time_ms <= targetTimeMs) {
        lo = mid + 1;
      } else {
        hi = mid;
      }
    }
    return lo;
  }

  /** Binary search the count of events whose seq <= targetSeq. */
  private countEventsAtOrBeforeSeq(targetSeq: number): number {
    let lo = 0;
    let hi = this.events.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (this.events[mid].seq <= targetSeq) {
        lo = mid + 1;
      } else {
        hi = mid;
      }
    }
    return lo;
  }

  cursorAtTime(simTimeMs: number): { timeMs: number; seq: number; eventCount: number } {
    const safeTime = Number.isFinite(simTimeMs) ? simTimeMs : 0;
    const clampedTime = Math.max(0, Math.min(safeTime, this.meta.duration_ms));
    const count = this.countEventsAtOrBefore(clampedTime);
    const seq = count > 0 ? this.events[count - 1].seq : 0;
    return { timeMs: clampedTime, seq, eventCount: count };
  }

  private visibleEventsAtCount(eventCount: number): DomainEvent[] {
    if (this.cachedVisibleCount === eventCount) {
      return this.cachedVisibleEvents;
    }
    this.cachedVisibleCount = eventCount;
    this.cachedVisibleEvents = this.events.slice(0, eventCount);
    return this.cachedVisibleEvents;
  }

  recentDialogueEventsAt(maxSeq: number, maxCount = 80): DomainEvent[] {
    if (this.cachedDialogueSeq === maxSeq && this.cachedDialogueLimit === maxCount) {
      return this.cachedDialogueEvents;
    }
    let lo = 0;
    let hi = this.dialogueEvents.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (this.dialogueEvents[mid].seq <= maxSeq) {
        lo = mid + 1;
      } else {
        hi = mid;
      }
    }
    const start = Math.max(0, lo - Math.max(0, maxCount));
    this.cachedDialogueSeq = maxSeq;
    this.cachedDialogueLimit = maxCount;
    this.cachedDialogueEvents = this.dialogueEvents.slice(start, lo);
    return this.cachedDialogueEvents;
  }

  private stateAtEventCount(eventCount: number): MutableReplayState {
    const seq = eventCount > 0 ? this.events[eventCount - 1].seq : 0;
    if (this.cachedState && this.cachedEventCount === eventCount && this.cachedSeq === seq) {
      return this.cachedState;
    }

    // Binary search nearest keyframe with kf.eventIndex <= eventCount.
    let lo = 0;
    let hi = this.keyframes.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >>> 1;
      if (this.keyframes[mid].eventIndex <= eventCount) {
        lo = mid;
      } else {
        hi = mid - 1;
      }
    }
    const base = this.keyframes[lo];

    // Incremental forward advance when cachedState is closer than the nearest keyframe.
    if (
      this.cachedState
      && this.cachedEventCount >= 0
      && this.cachedEventCount < eventCount
      && (eventCount - this.cachedEventCount) < (eventCount - base.eventIndex)
    ) {
      for (let i = this.cachedEventCount; i < eventCount; i += 1) {
        this.projector.apply(this.cachedState, this.events[i]);
      }
      this.cachedEventCount = eventCount;
      this.cachedSeq = seq;
      return this.cachedState;
    }

    const working = cloneMutableReplayState(base.state);
    for (let i = base.eventIndex; i < eventCount; i += 1) {
      this.projector.apply(working, this.events[i]);
    }
    this.cachedSeq = seq;
    this.cachedEventCount = eventCount;
    this.cachedState = working;
    return working;
  }

  projectAtTime(simTimeMs: number): ReplayProjectedFrame {
    const { timeMs: clampedTime, seq, eventCount: count } = this.cursorAtTime(simTimeMs);
    const projected = this.stateAtEventCount(count);
    return {
      run: materializeRunState(this.meta.initial_state, projected, clampedTime),
      visibleEvents: this.visibleEventsAtCount(count),
      timeMs: clampedTime,
      seq,
    };
  }

  projectCanvasFrameAtTime(simTimeMs: number, maxDialogueEvents = 80): ReplayProjectedFrame {
    const { timeMs: clampedTime, seq, eventCount: count } = this.cursorAtTime(simTimeMs);
    const projected = this.stateAtEventCount(count);
    return {
      run: materializeRunState(this.meta.initial_state, projected, clampedTime),
      visibleEvents: this.recentDialogueEventsAt(seq, maxDialogueEvents),
      timeMs: clampedTime,
      seq,
    };
  }

  projectAtSeq(targetSeq: number, simTimeMs?: number): ReplayProjectedFrame {
    const safeTime = simTimeMs !== undefined && Number.isFinite(simTimeMs)
      ? Math.max(0, Math.min(simTimeMs, this.meta.duration_ms))
      : undefined;
    const count = Math.min(
      this.countEventsAtOrBeforeSeq(Math.max(0, targetSeq)),
      safeTime === undefined ? Infinity : this.countEventsAtOrBefore(safeTime),
    );
    const projected = this.stateAtEventCount(count);
    const seq = count > 0 ? this.events[count - 1].seq : 0;
    const effectiveTime = safeTime !== undefined
      ? safeTime
      : Math.max(0, Math.min(projected.simTimeMs, this.meta.duration_ms));
    return {
      run: materializeRunState(this.meta.initial_state, projected, effectiveTime),
      visibleEvents: this.visibleEventsAtCount(count),
      timeMs: effectiveTime,
      seq,
    };
  }

  projectCanvasFrameAtSeq(targetSeq: number, simTimeMs?: number, maxDialogueEvents = 80): ReplayProjectedFrame {
    const safeTime = simTimeMs !== undefined && Number.isFinite(simTimeMs)
      ? Math.max(0, Math.min(simTimeMs, this.meta.duration_ms))
      : undefined;
    const count = Math.min(
      this.countEventsAtOrBeforeSeq(Math.max(0, targetSeq)),
      safeTime === undefined ? Infinity : this.countEventsAtOrBefore(safeTime),
    );
    const projected = this.stateAtEventCount(count);
    const seq = count > 0 ? this.events[count - 1].seq : 0;
    const effectiveTime = safeTime !== undefined
      ? safeTime
      : Math.max(0, Math.min(projected.simTimeMs, this.meta.duration_ms));
    return {
      run: materializeRunState(this.meta.initial_state, projected, effectiveTime),
      visibleEvents: this.recentDialogueEventsAt(seq, maxDialogueEvents),
      timeMs: effectiveTime,
      seq,
    };
  }
}

// Python compares Unicode code points, including supplementary characters.
function compareAgentIds(a: string, b: string): number {
  const left = Array.from(a);
  const right = Array.from(b);
  for (let i = 0; i < Math.min(left.length, right.length); i++) {
    const delta = left[i].codePointAt(0)! - right[i].codePointAt(0)!;
    if (delta) return delta;
  }
  return left.length - right.length;
}

/**
 * Deterministic initial slot staggering matching backend `assign_initial_agent_positions`.
 * Groups agents by spawn, sorts by ID with the optional player last, and assigns
 * `slots[idx % slots.length]` (falling back to `[spot.tile]` when `slots` is absent/empty).
 */
export function assignInitialSlotPositions(
  map: MapPublicView,
  agents: ReadonlyArray<{
    agent_id: string;
    tier?: string;
    initial_location_id?: string | null;
    location_id?: string | null;
  }>,
): Record<string, Position> {
  const spotsById = new Map(map.spots.map((spot) => [spot.location_id, spot]));
  const grouped = new Map<string, string[]>();
  for (const agent of agents) {
    const locId = agent.initial_location_id ?? agent.location_id;
    if (!locId || !spotsById.has(locId)) continue;
    const list = grouped.get(locId) ?? [];
    list.push(agent.agent_id);
    grouped.set(locId, list);
  }

  const assigned: Record<string, Position> = Object.create(null);
  for (const [locId, agentIds] of grouped.entries()) {
    const spot = spotsById.get(locId)!;
    const slots = spot.slots && spot.slots.length > 0 ? spot.slots : [spot.tile];
    const playerId = agents.find(a => a.tier === 'player')?.agent_id;
    const sortedIds = [...agentIds].sort((a, b) =>
      Number(a === playerId) - Number(b === playerId) || compareAgentIds(a, b));
    sortedIds.forEach((agentId, idx) => {
      const slot = slots[idx % slots.length];
      assigned[agentId] = {
        x: (slot.x + 0.5) * map.tile_size_px,
        y: (slot.y + 0.5) * map.tile_size_px,
        tile_x: slot.x,
        tile_y: slot.y,
        arena_id: spot.arena_id,
      };
    });
  }
  return assigned;
}
