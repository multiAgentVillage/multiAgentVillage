import type { AgentSummary, MoveAction, Position } from '../../api/simulation.ts';
import type { FacingDirection } from './map/types.ts';

type ClockSample = { simTimeMs: number; receivedAtMs: number; speed: number };

export type DisplayClock = {
  timeMs: number;
  frameAtMs: number;
  sample: ClockSample;
};

const correctionWindowMs = 1_500;
const maxSpeedAdjustment = 0.15;
const pathCatchUpSpeed = 1.15;

export type DisplayMove = { action: MoveAction; startsOnDisplayMs: number };
export type DisplayTurn = {
  action: MoveAction;
  fromTimeMs: number;
  turnTimeMs: number;
  startsOnDisplayMs: number;
  endsOnDisplayMs: number;
};

export interface MotionPose {
  x: number;
  y: number;
  direction: FacingDirection;
}

export function resolveDirection(
  dx: number,
  dy: number,
  fallback: FacingDirection = 'down',
): FacingDirection {
  const epsilon = 1e-6;
  if (Math.abs(dx) < epsilon && Math.abs(dy) < epsilon) return fallback;
  if (Math.abs(dx) >= Math.abs(dy)) return dx >= 0 ? 'right' : 'left';
  return dy >= 0 ? 'down' : 'up';
}

export function moveTime(move: DisplayMove, displayTimeMs: number): number {
  // A new action can reach the browser after it has already begun. Begin at
  // the visible origin and close any time gap gradually along the same path.
  const elapsed = Math.max(0, displayTimeMs - move.startsOnDisplayMs);
  return Math.min(displayTimeMs, move.action.started_at_ms + elapsed * pathCatchUpSpeed);
}

export function isMoveVisible(move: DisplayMove | undefined, displayTimeMs: number): move is DisplayMove {
  return move !== undefined && moveTime(move, displayTimeMs) < move.action.ends_at_ms;
}

export function moveEndOnDisplay(move: DisplayMove): number {
  const { started_at_ms, ends_at_ms } = move.action;
  return Math.max(ends_at_ms, move.startsOnDisplayMs + (ends_at_ms - started_at_ms) / pathCatchUpSpeed);
}

export function prepareDisplayTurn(previous: DisplayMove | undefined, next: MoveAction, displayTimeMs: number): DisplayTurn | undefined {
  if (!previous || previous.action.action_id !== next.replaces_action_id) return;
  const { action } = previous;
  const fromTimeMs = Math.max(action.started_at_ms, Math.min(action.ends_at_ms, moveTime(previous, displayTimeMs)));
  const turnTimeMs = Math.max(action.started_at_ms, Math.min(action.ends_at_ms, next.started_at_ms));
  const duration = Math.abs(turnTimeMs - fromTimeMs);
  if (duration === 0) return;
  return {
    action, fromTimeMs, turnTimeMs, startsOnDisplayMs: displayTimeMs,
    endsOnDisplayMs: displayTimeMs + duration / pathCatchUpSpeed,
  };
}

export function displayTurnPosition(turn: DisplayTurn, displayTimeMs: number): Position | undefined {
  const pose = displayTurnPose(turn, displayTimeMs);
  return pose ? { x: pose.x, y: pose.y } : undefined;
}

export function displayTurnPose(
  turn: DisplayTurn,
  displayTimeMs: number,
  fallback: FacingDirection = 'down',
): MotionPose | undefined {
  const elapsed = Math.max(0, displayTimeMs - turn.startsOnDisplayMs);
  const ratio = Math.min(1, elapsed / (turn.endsOnDisplayMs - turn.startsOnDisplayMs));
  const simTime = turn.fromTimeMs + (turn.turnTimeMs - turn.fromTimeMs) * ratio;
  const pose = movePose(turn.action, simTime, fallback);
  if (!pose) return undefined;
  // If turning backward along the previous route to catch up to an earlier turn point, flip direction.
  if (turn.turnTimeMs < turn.fromTimeMs) {
    const opposite: Record<FacingDirection, FacingDirection> = {
      down: 'up', up: 'down', left: 'right', right: 'left',
    };
    return { ...pose, direction: opposite[pose.direction] };
  }
  return pose;
}

export function startDisplayClock(sample: ClockSample, timeMs = sample.simTimeMs): DisplayClock {
  return { timeMs, frameAtMs: sample.receivedAtMs, sample };
}

export function syncDisplayClock(clock: DisplayClock, sample: ClockSample): DisplayClock {
  // A REST sample only updates the reference. Polling can see the same tick
  // twice or deliver it late, so it must not reset the displayed position.
  return sample.simTimeMs < clock.sample.simTimeMs ? clock : { ...clock, sample };
}

export function advanceDisplayClock(clock: DisplayClock, now: number): DisplayClock {
  if (now <= clock.frameAtMs) return clock;
  const elapsed = now - clock.frameAtMs;
  const { simTimeMs, receivedAtMs, speed } = clock.sample;
  const nominalTime = clock.timeMs + elapsed * speed;
  const referenceTime = simTimeMs + Math.max(0, now - receivedAtMs) * speed;
  const correction = Math.max(-maxSpeedAdjustment * speed, Math.min(
    maxSpeedAdjustment * speed, (referenceTime - nominalTime) / correctionWindowMs,
  ));
  return { ...clock, timeMs: nominalTime + elapsed * correction, frameAtMs: now };
}

/** Finish the visible tail of an authoritative arrival along the same route. */
export function unfinishedArrival(
  previous: DisplayMove | undefined, agent: Pick<AgentSummary, 'action' | 'location_id'>,
  sampledTimeMs: number, displayedTimeMs: number,
): DisplayMove | undefined {
  if (!isMoveVisible(previous, displayedTimeMs) || agent.action?.action_id === previous.action.action_id) return;
  if (agent.location_id === previous.action.to_location_id && sampledTimeMs >= previous.action.ends_at_ms) return previous;
}

function lastPathDirection(path: Position[], fallback: FacingDirection): FacingDirection {
  for (let i = path.length - 1; i >= 1; i -= 1) {
    const dx = path[i].x - path[i - 1].x;
    const dy = path[i].y - path[i - 1].y;
    if (Math.abs(dx) > 1e-6 || Math.abs(dy) > 1e-6) {
      return resolveDirection(dx, dy, fallback);
    }
  }
  return fallback;
}

function pointPoseAlongPath(path: Position[], ratio: number, fallback: FacingDirection): MotionPose | undefined {
  if (path.length === 0) return undefined;
  if (path.length === 1) return { x: path[0].x, y: path[0].y, direction: fallback };
  const distances = path.slice(1).map((next, i) => Math.hypot(next.x - path[i].x, next.y - path[i].y));
  const totalDistance = distances.reduce((sum, distance) => sum + distance, 0);
  if (totalDistance <= 0) {
    const end = path.at(-1)!;
    return { x: end.x, y: end.y, direction: fallback };
  }
  let remaining = Math.max(0, Math.min(1, ratio)) * totalDistance;
  for (let i = 0; i < distances.length; i += 1) {
    const distance = distances[i];
    if (distance > 0 && remaining <= distance) {
      const start = path[i];
      const end = path[i + 1];
      const fraction = remaining / distance;
      return {
        x: start.x + (end.x - start.x) * fraction,
        y: start.y + (end.y - start.y) * fraction,
        direction: resolveDirection(end.x - start.x, end.y - start.y, fallback),
      };
    }
    remaining -= distance;
  }
  const end = path.at(-1)!;
  return { x: end.x, y: end.y, direction: lastPathDirection(path, fallback) };
}

/** Apply each edge's duration first, then interpolate position and 4-way facing by distance. */
export function movePose(
  action: MoveAction,
  simTimeMs: number,
  fallback: FacingDirection = 'down',
): MotionPose | undefined {
  let elapsed = Math.max(0, Math.min(simTimeMs, action.ends_at_ms) - action.started_at_ms);
  for (const segment of action.segments) {
    if (elapsed <= segment.duration_ms) {
      return pointPoseAlongPath(segment.path, elapsed / segment.duration_ms, fallback);
    }
    elapsed -= segment.duration_ms;
  }
  const lastSegment = action.segments.at(-1);
  const lastPoint = lastSegment?.path.at(-1);
  if (!lastPoint || !lastSegment) return undefined;
  return { x: lastPoint.x, y: lastPoint.y, direction: lastPathDirection(lastSegment.path, fallback) };
}

/** Apply each edge's duration first, then interpolate by distance on its polyline. */
export function movePosition(action: MoveAction, simTimeMs: number): Position | undefined {
  const pose = movePose(action, simTimeMs);
  return pose ? { x: pose.x, y: pose.y } : undefined;
}
