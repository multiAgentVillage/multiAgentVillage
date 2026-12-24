import { ApiError, apiRequest } from './client';
import type { FieldError } from './client';
import type { ObjectRequest, ObjectSettings, WorldObject } from '../features/world-objects/types';

export type RunStatus = 'DRAFT' | 'READY' | 'RUNNING' | 'PAUSED' | 'FINISHED' | 'FAILED';
export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };

export interface RunSummary {
  run_id: string;
  name: string;
  status: RunStatus;
  sim_time_ms: number;
  last_seq: number;
  experiment_id: string;
  schema_version?: number;
  map_id?: string | null;
  simulation_mode?: 'rule' | 'hybrid';
  agent_count?: number;
  model_requests_used?: number;
  max_model_requests?: number;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface RunListFilters {
  status?: RunStatus;
  simulation_mode?: 'rule' | 'hybrid';
  map_id?: string;
  q?: string;
  limit?: number;
  offset?: number;
}

export interface RunListResponse {
  items: RunSummary[];
  total: number;
}

export interface DeleteRunResult {
  deleted: true;
  run_id: string;
}

export interface SnapshotCursor {
  seq: number;
  sim_time_ms: number;
}

export interface ReplayMeta {
  run_id: string;
  experiment_id: string;
  name: string;
  status: RunStatus;
  schema_version: number;
  map_id: string | null;
  simulation_mode: 'rule' | 'hybrid';
  duration_ms: number;
  total_seq: number;
  event_count: number;
  is_live_running: boolean;
  snapshot_cursors: SnapshotCursor[];
  initial_state: RunState;
}

export interface ReplayStateResponse {
  run_id: string;
  seq: number;
  sim_time_ms: number;
  snapshot_seq_used: number | null;
  state: RunState;
}

export interface Position {
  x: number;
  y: number;
  tile_x?: number;
  tile_y?: number;
  arena_id?: string | null;
}
export interface MoveSegment { route_id: string; path: Position[]; duration_ms: number }
export interface Route extends MoveSegment {
  from_location_id: string;
  to_location_id: string;
  bidirectional: boolean;
}
export interface MoveAction {
  action_id: string;
  type: 'MOVE';
  from_location_id: string | null;
  to_location_id: string | null;
  segments: MoveSegment[];
  started_at_ms: number;
  ends_at_ms: number;
  replaces_action_id?: string | null;
}
export interface DecisionStatus {
  status: 'idle' | 'pending' | 'running' | 'failed';
  source: 'rule' | 'model' | 'human';
  summary: string | null;
  error_code: string | null;
}
export interface Decision {
  source: 'rule' | 'model' | 'human';
  action: 'MOVE' | 'TALK' | 'WAIT' | 'JOIN_ACTIVITY' | 'PICK_UP' | 'PLACE';
  target: string | null;
  summary: string;
  memory_refs: string[];
  emoji?: string | null;
  activity_description?: string | null;
  message?: string | null;
}

export interface LocationNoteView {
  note_id: string;
  author_agent_id: string;
  text: string;
  sim_time_ms: number;
}

export interface LocationView {
  location_id: string;
  name: string;
  is_open: boolean;
  position: Position | null;
  sector_id?: string | null;
  arena_id?: string | null;
  object_name?: string | null;
  notes?: LocationNoteView[];
}

export interface CampusClock {
  start_at: string;
  time_multiplier: number;
  ms_per_tile: number;
}

export interface AgentSummary {
  activity_id?: string | null;
  activity_role?: 'host' | 'participant' | null;
  activity_kind?: string | null;
  is_sleeping?: boolean;
  expected_wake_at_sim_time_ms?: number | null;
  agent_id: string;
  name: string;
  location_id: string | null;
  location_name: string | null;
  position: Position | null;
  current_goal: string | null;
  action: MoveAction | null;
  plan_version: number;
  last_decision: Decision | null;
  decision_status: DecisionStatus | null;
  sprite_key?: string;
  tier?: 'core' | 'background' | 'player';
  arena_id?: string | null;
  emoji?: string | null;
  activity_description?: string | null;
  chatting_with?: string | null;
}

export interface RunBudgetView {
  used: number;
  reserved: number;
  max: number;
}

export interface ModelCallMetrics {
  total: number;
  succeeded: number;
  failed: number;
  timed_out: number;
  cancelled: number;
  running: number;
  invalid_output: number;
  avg_latency_ms: number | null;
  p95_latency_ms: number | null;
  total_input_tokens: number;
  total_output_tokens: number;
}

export interface DecisionMetrics {
  model_decisions: number;
  rule_decisions: number;
  rule_fallbacks: number;
  pending_jobs: number;
  running_jobs: number;
  completed_jobs: number;
  failed_jobs: number;
  cancelled_jobs: number;
  rejected_proposals: number;
}

export interface StreamGroupMetrics {
  name: string;
  consumers: number;
  pending: number;
  lag: number | null;
}

export interface RunMetrics {
  run_id: string;
  status: RunStatus;
  sim_time_ms: number;
  last_seq: number;
  sampled_at: string;
  simulation_mode: 'rule' | 'hybrid';
  agent_count: number;
  core_agent_count: number;
  background_agent_count: number;
  moving_agents: number;
  active_conversations: number;
  budget: RunBudgetView;
  model_calls: ModelCallMetrics;
  decisions: DecisionMetrics;
  outbox_unpublished: number;
  streams: StreamGroupMetrics[];
  redis_available: boolean;
}

export interface RunState extends RunSummary {
  player?: import('../features/player/controls').PlayerView | null;
  object_settings?: ObjectSettings | null;
  world_objects?: WorldObject[];
  campus_clock?: CampusClock | null;
  campus_time?: string | null;
  replay_schedules?: Record<string, AgentScheduleItem[]> | null;
  agents: AgentSummary[];
  locations: LocationView[];
  routes: Route[];
  activities?: ActivityView[];
  run_epoch: number;
  sim_speed: 1;
  sampled_at: string;
  recovery_reason: string | null;
  rule_status: { mode: 'rule' | 'hybrid'; status: 'ok' | 'degraded'; failed_jobs: number; message: string | null };
  map_id?: string | null;
  simulation_mode?: 'rule' | 'hybrid';
  budget?: RunBudgetView | null;
}

export type PublicSpeech = {
  activity_id: string;
  speaker_agent_id: string;
  speech_index: number;
  opportunity_index: number;
  message: string;
  kind: 'opening' | 'continuation' | 'recovery';
  recipient_agent_ids: string[];
}
export type ActivityView = import('./experiments').ActivityConfig & {
  status?: string;
  first_started_at_ms?: number | null;
  active_host_agent_id?: string | null;
  listener_agent_ids?: string[];
  participant_count?: number;
  speech_count?: number;
};

export interface DomainEvent {
  event_id: string;
  run_id: string;
  seq: number;
  type: string;
  schema_version: number;
  sim_time_ms: number;
  occurred_at: string;
  correlation_id: string;
  causation_id: string;
  payload: { [key: string]: JsonValue };
}

export interface EventPage {
  items: DomainEvent[];
  next_seq: number;
  has_more: boolean;
}

export interface NoticeRequest {
  request_id: string;
  type: 'PublishNotice';
  schema_version: 1;
  payload: { content: string; recipient_agent_ids: string[] };
}

export type ControlKind = 'ValidateConfig' | 'StartRun' | 'PauseRun' | 'ResumeRun' | 'StopRun';
export interface ControlRequest {
  request_id: string;
  type: ControlKind;
  schema_version: 1;
  payload: Record<string, never>;
}

export interface CommandReceipt {
  command_id: string;
  status: 'accepted' | 'pending' | 'deferred' | 'applied' | 'rejected';
  result_event_ids: string[];
  reason: string | null;
}

export interface AgentScheduleItem {
  schedule_id: string;
  at_sim_time_ms: number;
  target_location_id: string;
  target_location_name?: string | null;
  description: string;
  priority: 'high' | 'normal' | 'low';
  source: 'initial' | 'plan' | 'adjusted';
}

export interface Memory {
  category?: string | null;
  memory_id: string;
  source_event_id: string;
  content: string;
  sim_time_ms: number;
  importance?: number;
}

export interface AgentDetail extends AgentSummary {
  memories: Memory[];
  schedule?: AgentScheduleItem[];
}

export async function jsonRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const timeout = AbortSignal.timeout(10_000);
  const signal = init.signal ? AbortSignal.any([init.signal, timeout]) : timeout;
  const response = await apiRequest(path, { ...init, signal });
  if (!response.ok) {
    let detail = `请求失败（HTTP ${response.status}）`;
    let fields: FieldError[] = [];
    try {
      const body: unknown = await response.json();
      if (body && typeof body === 'object' && 'detail' in body) {
        if (typeof body.detail === 'string') detail = body.detail;
        else if (Array.isArray(body.detail)) {
          detail = '提交内容不符合要求，请检查后重试。';
          fields = body.detail.filter((field): field is FieldError => field != null
            && Array.isArray(field.loc) && typeof field.msg === 'string');
        }
      }
    } catch { /* Preserve the HTTP status when the proxy sends a non-JSON error. */ }
    throw new ApiError(detail, response.status, fields);
  }
  return response.json() as Promise<T>;
}

const runPath = (runId: string) => `/runs/${encodeURIComponent(runId)}`;

export function listRuns(signal?: AbortSignal): Promise<RunListResponse>;
export function listRuns(filters: RunListFilters, signal?: AbortSignal): Promise<RunListResponse>;
export function listRuns(
  filtersOrSignal?: RunListFilters | AbortSignal,
  maybeSignal?: AbortSignal,
): Promise<RunListResponse> {
  let filters: RunListFilters | undefined;
  let signal: AbortSignal | undefined = maybeSignal;
  if (filtersOrSignal instanceof AbortSignal) {
    signal = filtersOrSignal;
  } else {
    filters = filtersOrSignal;
  }
  const params = new URLSearchParams();
  if (filters?.status) params.set('status', filters.status);
  if (filters?.simulation_mode) params.set('simulation_mode', filters.simulation_mode);
  if (filters?.map_id) params.set('map_id', filters.map_id);
  if (filters?.q?.trim()) params.set('q', filters.q.trim());
  if (typeof filters?.limit === 'number') params.set('limit', String(filters.limit));
  if (typeof filters?.offset === 'number') params.set('offset', String(filters.offset));
  const query = params.toString();
  return jsonRequest<RunListResponse>(query ? `/runs?${query}` : '/runs', { signal });
}

export const deleteRun = (runId: string) =>
  jsonRequest<DeleteRunResult>(runPath(runId), { method: 'DELETE', headers:{'X-Campus-Action':'model'} });
export const getRunState = (runId: string, signal?: AbortSignal) =>
  jsonRequest<RunState>(`${runPath(runId)}/state`, { signal });
export const getRunMetrics = (runId: string, signal?: AbortSignal) =>
  jsonRequest<RunMetrics>(`${runPath(runId)}/metrics`, { signal });
export const activitySpeeches = (runId: string, id: string, seq: number, signal: AbortSignal) =>
  jsonRequest<EventPage>(`${runPath(runId)}/events?activity_id=${encodeURIComponent(id)}&public_speech=true&to_seq=${seq}&limit=200`, { signal });

export const listEvents = (runId: string, afterSeq: number, signal?: AbortSignal) =>
  jsonRequest<EventPage>(`${runPath(runId)}/events?after_seq=${afterSeq}&limit=100`, { signal });
export const getReplayMeta = (runId: string, signal?: AbortSignal) =>
  jsonRequest<ReplayMeta>(`${runPath(runId)}/replay/meta`, { signal });
export function getReplayState(
  runId: string,
  params: { seq?: number; sim_time_ms?: number },
  signal?: AbortSignal,
): Promise<ReplayStateResponse> {
  const query = new URLSearchParams();
  if (typeof params.seq === 'number') query.set('seq', String(Math.max(0, Math.floor(params.seq))));
  if (typeof params.sim_time_ms === 'number') {
    query.set('sim_time_ms', String(Math.max(0, Math.floor(params.sim_time_ms))));
  }
  const qs = query.toString();
  return jsonRequest<ReplayStateResponse>(
    qs ? `${runPath(runId)}/replay/state?${qs}` : `${runPath(runId)}/replay/state`,
    { signal },
  );
}
export function listReplayEvents(
  runId: string,
  afterSeq: number,
  limit = 1000,
  toSeq?: number,
  signal?: AbortSignal,
): Promise<EventPage> {
  const query = new URLSearchParams({
    after_seq: String(Math.max(0, Math.floor(afterSeq))),
    limit: String(Math.max(1, Math.min(1000, Math.floor(limit)))),
  });
  if (typeof toSeq === 'number') {
    query.set('to_seq', String(Math.max(0, Math.floor(toSeq))));
  }
  return jsonRequest<EventPage>(`${runPath(runId)}/replay/events?${query.toString()}`, { signal });
}
export function getReplayAgent(
  runId: string,
  agentId: string,
  atSeq: number,
  simTimeMs?: number,
  signal?: AbortSignal,
): Promise<AgentDetail> {
  const query = new URLSearchParams({ at_seq: String(Math.max(0, Math.floor(atSeq))) });
  if (typeof simTimeMs === 'number') {
    query.set('sim_time_ms', String(Math.max(0, Math.floor(simTimeMs))));
  }
  return jsonRequest<AgentDetail>(
    `${runPath(runId)}/replay/agents/${encodeURIComponent(agentId)}?${query.toString()}`,
    { signal },
  );
}
export const submitCommand = (runId: string, request: NoticeRequest | ControlRequest | ObjectRequest) =>
  jsonRequest<CommandReceipt>(`${runPath(runId)}/commands`, {
    method: 'POST', headers: { 'X-Campus-Action':'model', 'Content-Type': 'application/json' }, body: JSON.stringify(request),
  });
export const publishNotice = (runId: string, request: NoticeRequest) => submitCommand(runId, request);
export const getCommand = (runId: string, commandId: string, signal?: AbortSignal) =>
  jsonRequest<CommandReceipt>(`${runPath(runId)}/commands/${encodeURIComponent(commandId)}`, { signal });
export const getAgent = (runId: string, agentId: string, signal?: AbortSignal) =>
  jsonRequest<AgentDetail>(`${runPath(runId)}/agents/${encodeURIComponent(agentId)}`, { signal });
