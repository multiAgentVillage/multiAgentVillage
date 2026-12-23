import type { AgentConfig, CampusConfig, ExperimentInput } from '../../api/experiments';

export interface AgentDraft extends Omit<AgentConfig, 'interests' | 'goals' | 'initial_memories'> {
  interests: string;
  goals: string;
  initial_memories: string;
}
export interface EditorDraft {
  config: CampusConfig;
  name: string;
  agents: AgentDraft[];
  experimentId?: string;
  // Editor-only state. Never included in ExperimentInput or copied to another template.
  memoryPreference?: { enabled: boolean; days: number };
}

export function memoryControl(draft: EditorDraft, locked: boolean) {
  const config = draft.config;
  if (config.schema_version !== 3 || config.simulation_mode !== 'hybrid' || !config.campus_clock) return null;
  return { disabled: locked, value: config.cognition ? 'on' : 'off' } as const;
}

export function changeDecisionSettings(
  draft: EditorDraft, locked: boolean, change: { mode: 'hybrid' | 'rule' } | { enabled: boolean } | { days: number },
): EditorDraft {
  if (locked || draft.config.schema_version !== 3) return draft;
  if (!('mode' in change) && !memoryControl(draft, locked)) return draft;
  const { cognition, ...config } = draft.config;
  const previous = draft.memoryPreference ?? {
    enabled: Boolean(cognition) || config.simulation_mode === 'rule',
    days: cognition?.budget_days ?? 1,
  };
  const mode = 'mode' in change ? change.mode : config.simulation_mode;
  const enabled = 'enabled' in change ? change.enabled : previous.enabled;
  const days = 'days' in change ? Math.min(100000, Math.max(1, Math.floor(change.days) || 1)) : previous.days;
  return {
    ...draft, memoryPreference: { enabled, days },
    config: {
      ...config, simulation_mode: mode,
      ...(mode === 'hybrid' && config.campus_clock && enabled
        ? { cognition: { version: 1 as const, budget_days: days } } : {}),
    },
  };
}

const TSINGHUA_BED_CAPACITY: ReadonlyArray<readonly [string, number]> = [
  ['dorm-303-beds', 4],
  ['dorm-301-beds', 4],
  ['dorm-302-beds', 4],
  ['dorm-grad-201-bed', 1],
  ['dorm-grad-202-bed', 1],
  ['dorm-grad-203-bed', 1],
  ['dorm-counselor-101-bed', 1],
  ['zhaolan-prof-1-bed', 1],
  ['zhaolan-prof-2-bed', 1],
];

export function maxAgentsForConfig(config: CampusConfig): number | null {
  if (config.schema_version !== 3) return null;
  if (config.map_id === 'tsinghua-grid-v1') return 18;
  return 25;
}

export function pickInitialLocationForNewAgent(draft: EditorDraft): string {
  const locations = draft.config.locations;
  if (!locations.length) return '';
  if (draft.config.schema_version === 3 && draft.config.map_id === 'tsinghua-grid-v1') {
    const valid = new Set(locations.map((loc) => loc.location_id));
    const counts = new Map<string, number>();
    for (const actor of draft.agents) {
      counts.set(actor.initial_location_id, (counts.get(actor.initial_location_id) ?? 0) + 1);
    }
    for (const [bedId, capacity] of TSINGHUA_BED_CAPACITY) {
      if (valid.has(bedId) && (counts.get(bedId) ?? 0) < capacity) {
        return bedId;
      }
    }
  }
  return locations[0].location_id;
}

export function createNewAgentDraft(
  draft: EditorDraft,
  availableSpriteKeys: readonly string[],
): AgentDraft {
  const existingIds = new Set(draft.agents.map((a) => a.agent_id));
  const existingNames = new Set(draft.agents.map((a) => a.name));
  const usedSprites = new Set(draft.agents.map((a) => a.sprite_key).filter(Boolean));

  let seq = 1;
  while (existingIds.has(`custom-agent-${seq}`)) seq += 1;
  const agent_id = `custom-agent-${seq}`;

  let nameSeq = 1;
  while (existingNames.has(`新同学${nameSeq}`)) nameSeq += 1;
  const name = `新同学${nameSeq}`;

  const spriteCandidates = availableSpriteKeys.filter((key) => key !== 'default');
  const sprite_key = spriteCandidates.find((key) => !usedSprites.has(key))
    ?? spriteCandidates[draft.agents.length % Math.max(1, spriteCandidates.length)]
    ?? 'student-1';

  return {
    agent_id,
    name,
    biography: '新加入清华园的成员，好奇心强，期待在校园里结识朋友并参与日常活动。',
    interests: '校园漫步\n图书馆自习',
    goals: '结识新同学并度过充实的一天',
    initial_location_id: pickInitialLocationForNewAgent(draft),
    schedule: [],
    tier: 'core',
    sprite_key,
    initial_memories: '',
    relationships: {},
  };
}

export function removeAgentFromDraft(
  draft: EditorDraft,
  removeIndex: number,
): {
  nextDraft: EditorDraft;
  nextIndex: number;
  reassignedActivities: string[];
  fallbackHostName?: string;
} | null {
  if (draft.config.schema_version !== 3 || draft.agents.length <= 1) return null;
  const removed = draft.agents[removeIndex];
  if (!removed) return null;

  const remaining = draft.agents
    .filter((_, idx) => idx !== removeIndex)
    .map((actor) => {
      if (!actor.relationships || !(removed.agent_id in actor.relationships)) return actor;
      const nextRel = { ...actor.relationships };
      delete nextRel[removed.agent_id];
      return { ...actor, relationships: nextRel };
    });

  const fallbackHost = remaining[0];
  const reassignedActivities: string[] = [];
  const nextActivities = draft.config.activities.map((act) => {
    if (act.activity_type === 'hosted' && act.host_agent_id === removed.agent_id) {
      reassignedActivities.push(act.name);
      return { ...act, host_agent_id: fallbackHost.agent_id };
    }
    return act;
  });

  return {
    nextDraft: {
      ...draft,
      agents: remaining,
      config: { ...draft.config, activities: nextActivities },
    },
    nextIndex: Math.min(removeIndex, remaining.length - 1),
    reassignedActivities,
    fallbackHostName: reassignedActivities.length ? fallbackHost.name : undefined,
  };
}

export function makeDraft(config: CampusConfig, name: string, experimentId?: string): EditorDraft {
  return { config, name, experimentId, agents: config.agents.map((agent) => ({
    ...agent,
    interests: agent.interests.join('\n'),
    goals: agent.goals.join('\n'),
    initial_memories: (agent.initial_memories ?? []).join('\n'),
  })) };
}

export function experimentInput(draft: EditorDraft): ExperimentInput {
  const lines = (value: string) => value.split('\n').map((part) => part.trim()).filter(Boolean);
  const isV3 = draft.config.schema_version === 3;
  return {
    name: draft.name,
    config: { ...draft.config, name: draft.name, agents: draft.agents.map((agent) => {
      const { initial_memories: rawMemories, ...rest } = agent;
      return {
        ...rest,
        interests: lines(agent.interests),
        goals: lines(agent.goals),
        ...(isV3 ? { initial_memories: lines(rawMemories) } : {}),
      };
    }) },
  };
}
