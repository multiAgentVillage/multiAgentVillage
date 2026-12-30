import type { AgentConfig, CampusConfig, ExperimentInput } from '../../api/experiments';

export const MAX_RELATIONSHIPS_PER_AGENT = 20;
export const MAX_RELATIONSHIP_TEXT_CHARS = 200;

export interface RelationshipDraft {
  key: string;
  target: string;
  description: string;
}

export interface AgentDraft extends Omit<AgentConfig, 'interests' | 'goals' | 'initial_memories' | 'relationships'> {
  interests: string;
  goals: string;
  initial_memories: string;
  relationships: RelationshipDraft[];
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

/** Enforce the cap on a new copy, without changing a shared template. */
export function limitTeacherDraft(draft: EditorDraft, limit: number | undefined): EditorDraft {
  if (limit === undefined || draft.config.schema_version !== 3) return draft;
  const next = limit === 0 ? changeDecisionSettings(draft, false, { mode: 'rule' }) : draft;
  if (next.config.schema_version !== 3) return next;
  const budget = next.config.budget;
  return { ...next, config: { ...next.config,
    budget: { ...budget, max_model_requests: Math.min(limit, budget.max_model_requests) } } };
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

export function maxAgentsForConfig(config: CampusConfig, withPlayer = false): number | null {
  if (config.schema_version !== 3) return null;
  if (config.map_id === 'tsinghua-grid-v1') return 18;
  return withPlayer ? 26 : 25;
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
    relationships: [],
  };
}

let relationshipRowCounter = 0;
export function nextRelationshipRowKey(): string {
  relationshipRowCounter += 1;
  return `rel-${relationshipRowCounter}`;
}

export function syncRelationshipToPeer(
  draft: EditorDraft,
  fromAgentIndex: number,
  targetKey: string,
  description: string,
): {
  nextDraft: EditorDraft;
  peerName?: string;
  status: 'added' | 'updated' | 'limit' | 'invalid';
} {
  const fromAgent = draft.agents[fromAgentIndex];
  const trimmedDesc = description.trim().slice(0, MAX_RELATIONSHIP_TEXT_CHARS);
  if (!fromAgent || !targetKey.trim() || !trimmedDesc) {
    return { nextDraft: draft, status: 'invalid' };
  }
  const peerIndex = draft.agents.findIndex(
    (item, idx) => idx !== fromAgentIndex && (item.agent_id === targetKey || item.name === targetKey),
  );
  if (peerIndex < 0) {
    return { nextDraft: draft, status: 'invalid' };
  }
  const peer = draft.agents[peerIndex];
  const existingIdx = peer.relationships.findIndex(
    (row) => row.target === fromAgent.agent_id || row.target === fromAgent.name,
  );
  if (existingIdx < 0 && peer.relationships.length >= MAX_RELATIONSHIPS_PER_AGENT) {
    return { nextDraft: draft, peerName: peer.name, status: 'limit' };
  }
  const nextPeerRelationships = existingIdx >= 0
    ? peer.relationships.map((row, idx) =>
        idx === existingIdx ? { ...row, target: fromAgent.agent_id, description: trimmedDesc } : row)
    : [...peer.relationships, { key: nextRelationshipRowKey(), target: fromAgent.agent_id, description: trimmedDesc }];

  return {
    nextDraft: {
      ...draft,
      agents: draft.agents.map((actor, idx) =>
        idx === peerIndex ? { ...actor, relationships: nextPeerRelationships } : actor),
    },
    peerName: peer.name,
    status: existingIdx >= 0 ? 'updated' : 'added',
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
      const nextRel = actor.relationships.filter(
        (row) => row.target !== removed.agent_id && row.target !== removed.name,
      );
      return nextRel.length === actor.relationships.length ? actor : { ...actor, relationships: nextRel };
    });

  const fallbackHost = remaining.find(actor => actor.tier !== 'player');
  if (!fallbackHost && draft.config.activities.some(
    act => act.activity_type === 'hosted' && act.host_agent_id === removed.agent_id,
  )) return null;
  const reassignedActivities: string[] = [];
  const nextActivities = draft.config.activities.map((act) => {
    if (fallbackHost && act.activity_type === 'hosted' && act.host_agent_id === removed.agent_id) {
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
    fallbackHostName: reassignedActivities.length ? fallbackHost?.name : undefined,
  };
}

export function makeDraft(config: CampusConfig, name: string, experimentId?: string): EditorDraft {
  const byId = new Set(config.agents.map((actor) => actor.agent_id));
  const nameMatches = new Map<string, string[]>();
  for (const actor of config.agents) {
    const trimmed = actor.name.trim();
    if (!trimmed) continue;
    const list = nameMatches.get(trimmed) ?? [];
    list.push(actor.agent_id);
    nameMatches.set(trimmed, list);
  }
  return { config, name, experimentId, agents: config.agents.map((agent) => {
    const seenTargets = new Set<string>();
    const relationships: RelationshipDraft[] = [];
    for (const [rawKey, rawDesc] of Object.entries(agent.relationships ?? {})) {
      let target = rawKey;
      if (!byId.has(rawKey)) {
        const ids = nameMatches.get(rawKey);
        if (ids && ids.length === 1 && ids[0] !== agent.agent_id) {
          target = ids[0];
        }
      }
      if (target === agent.agent_id || seenTargets.has(target)) continue;
      seenTargets.add(target);
      relationships.push({
        key: nextRelationshipRowKey(),
        target,
        description: rawDesc,
      });
    }
    return {
      ...agent,
      interests: agent.interests.join('\n'),
      goals: agent.goals.join('\n'),
      initial_memories: (agent.initial_memories ?? []).join('\n'),
      relationships,
    };
  }) };
}

export function experimentInput(draft: EditorDraft): ExperimentInput {
  const lines = (value: string) => value.split('\n').map((part) => part.trim()).filter(Boolean);
  const isV3 = draft.config.schema_version === 3;
  return {
    name: draft.name,
    config: { ...draft.config, name: draft.name, agents: draft.agents.map((agent) => {
      const { initial_memories: rawMemories, relationships: rawRelationships, ...rest } = agent;
      const relationships: Record<string, string> = {};
      if (isV3) {
        for (const row of rawRelationships.slice(0, MAX_RELATIONSHIPS_PER_AGENT)) {
          const key = row.target.trim();
          const desc = row.description.trim().slice(0, MAX_RELATIONSHIP_TEXT_CHARS);
          if (key && desc) {
            relationships[key] = desc;
          }
        }
      }
      return {
        ...rest,
        interests: lines(agent.interests),
        goals: lines(agent.goals),
        ...(isV3 ? { initial_memories: lines(rawMemories), relationships } : {}),
      };
    }) },
  };
}
