import type { AgentSummary, MoveAction, Position } from '../../api/simulation.ts';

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
  return { action, fromTimeMs, turnTimeMs, startsOnDisplayMs: displayTimeMs,
    endsOnDisplayMs: displayTimeMs + duration / pathCatchUpSpeed };
}

export function displayTurnPosition(turn: DisplayTurn, displayTimeMs: number): Position | undefined {
  const elapsed = Math.max(0, displayTimeMs - turn.startsOnDisplayMs);
  const ratio = Math.min(1, elapsed / (turn.endsOnDisplayMs - turn.startsOnDisplayMs));
  return movePosition(turn.action, turn.fromTimeMs + (turn.turnTimeMs - turn.fromTimeMs) * ratio);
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

function pointAlongPath(path: Position[], ratio: number): Position | undefined {
  if (path.length < 2) return path[0];
  const distances = path.slice(1).map((next, i) => Math.hypot(next.x - path[i].x, next.y - path[i].y));
  let remaining = ratio * distances.reduce((sum, distance) => sum + distance, 0);
  for (let i = 0; i < distances.length; i += 1) {
    const distance = distances[i];
    if (distance > 0 && remaining <= distance) {
      const start = path[i];
      const end = path[i + 1];
      const fraction = remaining / distance;
      return { x: start.x + (end.x - start.x) * fraction, y: start.y + (end.y - start.y) * fraction };
    }
    remaining -= distance;
  }
  return path.at(-1);
}

/** Apply each edge's duration first, then interpolate by distance on its polyline. */
export function movePosition(action: MoveAction, simTimeMs: number): Position | undefined {
  let elapsed = Math.max(0, Math.min(simTimeMs, action.ends_at_ms) - action.started_at_ms);
  for (const segment of action.segments) {
    if (elapsed <= segment.duration_ms) return pointAlongPath(segment.path, elapsed / segment.duration_ms);
    elapsed -= segment.duration_ms;
  }
  return action.segments.at(-1)?.path.at(-1);
}
