import type { AgentSummary } from '../../api/simulation';

export type SpritePhase = 'idle' | 'moving' | 'paused' | 'disconnected' | 'stopped';

/** Replace this visual with art. CampusMap owns coordinates, time, and selection. */
export function AgentSprite({ agent, phase, selected }: {
  agent: AgentSummary; phase: SpritePhase; selected: boolean;
}) {
  return <span aria-hidden="true" className={`map-sprite ${selected ? 'is-selected' : ''}`} data-phase={phase}>
    <span className="map-sprite-avatar">{agent.name.slice(0, 1)}</span>
    <span className="map-sprite-name">{agent.name}</span>
  </span>;
}
