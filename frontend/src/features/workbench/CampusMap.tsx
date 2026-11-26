import { Card, Empty, Tag } from 'antd';
import { memo } from 'react';
import type { Route, RunState } from '../../api/simulation';
import { AgentSprite } from './AgentSprite';
import type { SpritePhase } from './AgentSprite';
import { displayTurnPosition, isMoveVisible, movePosition, moveTime } from './map-motion';
import { useMapMotion } from './useMapMotion';

const viewWidth = 800;
const viewHeight = 500;
const emptyRoutes: Route[] = [];

const RouteLayer = memo(function RouteLayer({ routes }: { routes: Route[] }) {
  return <svg className="map-routes" viewBox={`0 0 ${viewWidth} ${viewHeight}`}
    preserveAspectRatio="none" fill="none" stroke="#adbbb1" strokeWidth="4" strokeLinecap="round"
    strokeLinejoin="round" aria-hidden="true">
    {routes.map((route) => <polyline key={route.route_id}
      points={route.path.map(({ x, y }) => `${x},${y}`).join(' ')} />)}
  </svg>;
});

const LocationLayer = memo(function LocationLayer({ locations }: { locations: RunState['locations'] }) {
  return locations.map(({ location_id, name, position }) => position && (
    <div key={location_id} className="map-location"
      style={{ left: `${position.x / viewWidth * 100}%`, top: `${position.y / viewHeight * 100}%` }}>
      <span className="map-location-pin" /><span>{name}</span>
    </div>
  ));
});

function spritePhase(locationId: string | null, moving: boolean, status: RunState['status'], connected: boolean): SpritePhase {
  if (status === 'FINISHED' && !locationId) return 'stopped';
  if (!moving) return 'idle';
  if (!connected) return 'disconnected';
  if (status === 'PAUSED') return 'paused';
  return status === 'RUNNING' ? 'moving' : 'idle';
}

type MapProps = {
  run: RunState; connected: boolean; selected?: string; onSelect: (id: string) => void;
};

function CampusMapSurface({ run, connected, selected, onSelect }: MapProps) {
  const { timeMs, motions, agents } = useMapMotion(run, connected);
  const byId = new Map(run.locations.map(location => [location.location_id, location.position]));
  return <div className="campus-map" data-testid="campus-map" data-sim-time-ms={Math.floor(timeMs)}>
    <RouteLayer routes={run.routes ?? emptyRoutes} />
    <LocationLayer locations={run.locations} />
    {agents.map((agent) => {
      const motion = motions.get(agent.agent_id);
      const action = isMoveVisible(motion?.arriving, timeMs) ? motion.arriving : motion?.current;
      const turn = motion?.turn && timeMs < motion.turn.endsOnDisplayMs ? motion.turn : undefined;
      const moving = Boolean(turn) || isMoveVisible(action, timeMs);
      const phase = spritePhase(agent.location_id, moving, run.status, connected);
      let trackedPosition;
      if (run.status === 'RUNNING') {
        if (turn) trackedPosition = displayTurnPosition(turn, timeMs);
        else if (action) trackedPosition = movePosition(action.action, moveTime(action, timeMs));
      }
      const position = trackedPosition ?? agent.position ?? (agent.location_id ? byId.get(agent.location_id) : undefined);
      if (!position) return null;
      return <button key={agent.agent_id} type="button" aria-label={`定位${agent.name}`} aria-pressed={agent.agent_id === selected}
        className="map-agent" data-testid={`map-agent-${agent.agent_id}`} data-x={position.x} data-y={position.y}
        data-action-id={agent.action?.action_id} data-phase={phase}
        style={{ left: `${position.x / viewWidth * 100}%`, top: `${position.y / viewHeight * 100}%` }}
        onClick={() => onSelect(agent.agent_id)}>
        <AgentSprite agent={agent} phase={phase} selected={agent.agent_id === selected} />
      </button>;
    })}
  </div>;
}

export function CampusMap(props: MapProps) {
  const { run } = props;
  return <Card title="校园地图" extra={(run.routes?.length ?? 0) === 0 ? <Tag>旧版演示</Tag> : undefined}>
    {run.locations.some(location => location.position) ? <CampusMapSurface {...props} />
      : <Empty description="这次运行没有地图坐标。" image={Empty.PRESENTED_IMAGE_SIMPLE} />}
  </Card>;
}
