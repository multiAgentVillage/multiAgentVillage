import type { AgentSummary, Point, RunState } from '../../api/simulation.ts';

export function alongPath(path: Point[], fraction: number): Point {
  if (!path.length) return { x: 0, y: 0 };
  const lengths = path.slice(1).map((p, i) => Math.hypot(p.x - path[i].x, p.y - path[i].y));
  let distance = lengths.reduce((sum, n) => sum + n, 0) * Math.max(0, Math.min(1, fraction));
  for (let i = 0; i < lengths.length; i++) {
    if (distance <= lengths[i] && lengths[i] > 0) {
      const t = distance / lengths[i];
      return { x: path[i].x + (path[i + 1].x - path[i].x) * t, y: path[i].y + (path[i + 1].y - path[i].y) * t };
    }
    distance -= lengths[i];
  }
  return path[path.length - 1];
}

export function agentPosition(agent: AgentSummary, simTime: number): Point | undefined {
  if (!agent.action?.segments.length) return agent.position ?? undefined;
  let elapsed = Math.max(0, simTime - agent.action.started_at_ms);
  for (const segment of agent.action.segments) {
    if (elapsed <= segment.duration_ms) return alongPath(segment.path, elapsed / segment.duration_ms);
    elapsed -= segment.duration_ms;
  }
  return agent.action.segments.at(-1)!.path.at(-1);
}

export function displayTime(run: RunState, elapsed: number, connected: boolean): number {
  return run.sim_time_ms + (run.status === 'RUNNING' && connected ? Math.max(0, elapsed) * (run.sim_speed ?? 1) : 0);
}
