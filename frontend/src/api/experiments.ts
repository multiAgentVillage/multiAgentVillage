import { jsonRequest } from './simulation';
import type { Position, Route, RunSummary } from './simulation';

export interface ScheduleItem {
  schedule_id: string | null;
  at_sim_time_ms: number | null;
  target_location_id: string;
}

export interface AgentConfig {
  agent_id: string;
  name: string;
  biography: string;
  interests: string[];
  goals: string[];
  initial_location_id: string;
  schedule: ScheduleItem[];
}

export interface CampusConfig {
  schema_version: 2;
  name: string;
  seed: number;
  locations: { location_id: string; name: string; position: Position; capacity: number | null }[];
  routes: Route[];
  agents: AgentConfig[];
  activities: { activity_id: string; name: string; location_id: string; starts_at_ms: number; ends_at_ms: number }[];
}

export interface ExperimentSummary { experiment_id: string; name: string; updated_at: string }
export interface Experiment extends ExperimentSummary { config: CampusConfig | { schema_version?: 1 } }
export interface ExperimentInput { name: string; config: CampusConfig }
export interface ExperimentCreation extends ExperimentInput { experiment_id: string }
export interface RunCreation { run_id: string; experiment_id: string }

const experimentPath = (id: string) => `/experiments/${encodeURIComponent(id)}`;
const data = (method: 'POST' | 'PUT', payload: object) => ({
  method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
});

export const getTemplate = () => jsonRequest<{ template_id: 'campus-w2'; name: string; config: CampusConfig }>('/templates/campus-w2');
export const listExperiments = (signal?: AbortSignal) =>
  jsonRequest<{ items: ExperimentSummary[] }>('/experiments', { signal });
export const getExperiment = (id: string) => jsonRequest<Experiment>(experimentPath(id));
export const createExperiment = (input: ExperimentCreation) => jsonRequest<Experiment>('/experiments', data('POST', input));
export const replaceExperiment = (id: string, input: ExperimentInput) =>
  jsonRequest<Experiment>(experimentPath(id), data('PUT', input));
export const createRun = (input: RunCreation) => jsonRequest<RunSummary>('/runs', data('POST', input));
