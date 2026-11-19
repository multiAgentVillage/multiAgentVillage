import { ApiError, apiRequest } from './client.ts';

export type RunStatus = 'DRAFT' | 'READY' | 'RUNNING' | 'PAUSED' | 'FINISHED' | 'FAILED';
export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };

export interface RunSummary {
  run_id: string;
  name: string;
  status: RunStatus;
  sim_time_ms: number;
  last_seq: number;
  experiment_id?: string | null;
}

export interface Point { x: number; y: number }
export interface Segment { route_id: string; path: Point[]; duration_ms: number }
export interface MoveAction {
  action_id: string; type: 'MOVE'; from_location_id: string; to_location_id: string;
  segments: Segment[]; started_at_ms: number; ends_at_ms: number;
}
export interface DecisionStatus { status: 'idle' | 'pending' | 'running' | 'failed'; source: 'rule'; summary: string | null; error_code: string | null }

export interface AgentSummary {
  agent_id: string;
  name: string;
  location_id: string | null;
  location_name: string | null;
  position?: Point | null;
  current_goal?: string | null;
  action?: MoveAction | null;
  plan_version?: number;
  last_decision?: { source: string; action: string; target: string | null; summary: string; memory_refs: string[] } | null;
  decision_status?: DecisionStatus;
}

export interface RunState extends RunSummary {
  agents: AgentSummary[];
  locations: { location_id: string; name: string; is_open: boolean; position?: Point | null }[];
  routes?: Route[];
  run_epoch?: number;
  sim_speed?: 1;
  sampled_at?: string;
  recovery_reason?: string | null;
  rule_status?: { mode: 'rule'; status: 'ok' | 'degraded'; failed_jobs: number; message: string | null } | null;
}

export interface ScheduleItem { schedule_id: string; at_sim_time_ms: number; target_location_id: string }
export interface AgentConfig { agent_id: string; name: string; biography: string; interests: string[]; goals: string[]; initial_location_id: string; schedule: ScheduleItem[] }
export interface Route extends Segment { from_location_id: string; to_location_id: string; bidirectional: boolean }
export interface CampusConfig {
  schema_version: number; name: string; seed: number;
  locations: { location_id: string; name: string; position: Point; capacity: number | null }[];
  routes: Route[]; agents: AgentConfig[];
  activities: { activity_id: string; name: string; location_id: string; starts_at_ms: number; ends_at_ms: number }[];
}
export interface Experiment { experiment_id: string; name: string; config: CampusConfig; updated_at: string }
export type ControlType = 'ValidateConfig' | 'StartRun' | 'PauseRun' | 'ResumeRun' | 'StopRun';
export interface ControlRequest { request_id: string; type: ControlType; schema_version: 1; payload: Record<string, never> }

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

export interface CommandReceipt {
  command_id: string;
  status: 'accepted' | 'pending' | 'deferred' | 'applied' | 'rejected';
  result_event_ids: string[];
  reason: string | null;
}

export interface Memory {
  memory_id: string;
  source_event_id: string;
  content: string;
  sim_time_ms: number;
}

export interface AgentDetail extends AgentSummary {
  memories: Memory[];
}

export async function jsonRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const timeout = AbortSignal.timeout(10_000);
  const signal = init.signal ? AbortSignal.any([init.signal, timeout]) : timeout;
  const response = await apiRequest(path, { ...init, signal });
  if (!response.ok) {
    let detail = `请求失败（HTTP ${response.status}）`;
    try {
      const body: unknown = await response.json();
      if (body && typeof body === 'object' && 'detail' in body) {
        if (typeof body.detail === 'string') detail = body.detail;
        else if (Array.isArray(body.detail)) throw new ApiError('提交内容不符合要求，请检查字段错误。', response.status, body.detail);
      }
    } catch (error) { if (error instanceof ApiError) throw error; }
    throw new ApiError(detail, response.status);
  }
  return response.json() as Promise<T>;
}

const runPath = (runId: string) => `/runs/${encodeURIComponent(runId)}`;

export const listRuns = (signal?: AbortSignal) =>
  jsonRequest<{ items: RunSummary[] }>('/runs', { signal });
export const getRunState = (runId: string, signal?: AbortSignal) =>
  jsonRequest<RunState>(`${runPath(runId)}/state`, { signal });
export const listEvents = (runId: string, afterSeq: number, signal?: AbortSignal) =>
  jsonRequest<EventPage>(`${runPath(runId)}/events?after_seq=${afterSeq}&limit=100`, { signal });
export const publishNotice = (runId: string, request: NoticeRequest) =>
  jsonRequest<CommandReceipt>(`${runPath(runId)}/commands`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(request),
  });
export const getCommand = (runId: string, commandId: string, signal?: AbortSignal) =>
  jsonRequest<CommandReceipt>(`${runPath(runId)}/commands/${encodeURIComponent(commandId)}`, { signal });
export const getAgent = (runId: string, agentId: string, signal?: AbortSignal) =>
  jsonRequest<AgentDetail>(`${runPath(runId)}/agents/${encodeURIComponent(agentId)}`, { signal });

const write = (method: string, body: unknown): RequestInit => ({ method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
export const getTemplate = (signal?: AbortSignal) => jsonRequest<{ template_id: string; name: string; config: CampusConfig }>('/templates/campus-w2', { signal });
export const listExperiments = (signal?: AbortSignal) => jsonRequest<{ items: Omit<Experiment, 'config'>[] }>('/experiments', { signal });
export const getExperiment = (id: string, signal?: AbortSignal) => jsonRequest<Experiment>(`/experiments/${encodeURIComponent(id)}`, { signal });
export const saveExperiment = (id: string, name: string, config: CampusConfig, existing: boolean) => jsonRequest<Experiment>(existing ? `/experiments/${encodeURIComponent(id)}` : '/experiments', write(existing ? 'PUT' : 'POST', existing ? { name, config } : { experiment_id: id, name, config }));
export const createRun = (request: { run_id: string; experiment_id: string }) => jsonRequest<RunSummary>('/runs', write('POST', request));
export const submitControl = (runId: string, request: ControlRequest) => jsonRequest<CommandReceipt>(`${runPath(runId)}/commands`, write('POST', request));
