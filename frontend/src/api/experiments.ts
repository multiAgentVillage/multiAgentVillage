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
  tier?: 'core' | 'background' | 'player';
  sprite_key?: string;
  initial_memories?: string[];
  relationships?: Record<string, string>;
}

export interface LocationConfig {
  location_id: string;
  name: string;
  position: Position;
  capacity: number | null;
}

export interface ActivityConfig {
  activity_type?: 'hosted' | 'open' | null;
  host_agent_id?: string | null;
  description?: string | null;
  participant_location_ids?: string[] | null;
  activity_id: string;
  name: string;
  location_id: string;
  starts_at_ms: number;
  ends_at_ms: number;
}

export interface CampusConfigV2 {
  schema_version: 2;
  name: string;
  seed: number;
  locations: LocationConfig[];
  routes: Route[];
  agents: AgentConfig[];
  activities: ActivityConfig[];
}

export interface CampusConfigV3 {
  cognition?: { version: 1; budget_days: number };
  world_objects?: import('../features/world-objects/types').ObjectSettings;
  campus_clock?: import('./simulation').CampusClock | null;
  meal_hours?: Record<'breakfast' | 'lunch' | 'dinner', [string, string]> | null;
  schema_version: 3;
  name: string;
  seed: number;
  map_id: string;
  simulation_mode: 'rule' | 'hybrid';
  budget: {
    max_model_requests: number;
    max_input_tokens_per_call: number;
    max_output_tokens_per_call: number;
  };
  perception: {
    vision_radius_tiles: number;
    attention_bandwidth: number;
    encounter_cooldown_ms: number;
  };
  dialogue: {
    max_turns: number;
    turn_duration_ms: number;
    max_message_chars: number;
  };
  locations: LocationConfig[];
  routes: Route[];
  agents: AgentConfig[];
  activities: ActivityConfig[];
}

export type CampusConfig = CampusConfigV2 | CampusConfigV3;

export interface ExperimentSummary { experiment_id: string; name: string; updated_at: string }
export interface Experiment extends ExperimentSummary { config: CampusConfig | { schema_version?: 1 } }
export interface ExperimentInput { name: string; config: CampusConfig }
export interface ExperimentCreation extends ExperimentInput { experiment_id: string }
export interface RunCreation { personal?:{preset:string;version:string}; run_id: string; experiment_id: string }

const experimentPath = (id: string) => `/experiments/${encodeURIComponent(id)}`;
const data = (method: 'POST' | 'PUT', payload: object) => ({
  method, headers: { 'X-Campus-Action':'model', 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
});

export type V3PresetName = 'demo8' | 'demo8_hybrid' | 'town25' | 'tsinghua17' | 'tsinghua17_hybrid';

export const getTemplate = () =>
  jsonRequest<{ template_id: 'campus-w2'; name: string; config: CampusConfigV2 }>('/templates/campus-w2');
export const getV3Template = (preset: V3PresetName = 'demo8') =>
  jsonRequest<{ template_id: 'campus-v3'; name: string; config: CampusConfigV3 }>(
    `/templates/campus-v3?preset=${encodeURIComponent(preset)}`,
  );
export const listExperiments = (signal?: AbortSignal) =>
  jsonRequest<{ items: ExperimentSummary[] }>('/experiments', { signal });
export const getExperiment = (id: string) => jsonRequest<Experiment>(experimentPath(id));
export const createExperiment = (input: ExperimentCreation) => jsonRequest<Experiment>('/experiments', data('POST', input));
export const replaceExperiment = (id: string, input: ExperimentInput) =>
  jsonRequest<Experiment>(experimentPath(id), data('PUT', input));
export const createRun = (input: RunCreation) => jsonRequest<RunSummary>('/runs', data('POST', input));
