import type { AgentConfig, CampusConfig, ExperimentInput } from '../../api/experiments';

export interface AgentDraft extends Omit<AgentConfig, 'interests' | 'goals' | 'initial_memories'> {
  interests: string;
  goals: string;
  initial_memories: string;
}
export interface EditorDraft { config: CampusConfig; name: string; agents: AgentDraft[]; experimentId?: string }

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
