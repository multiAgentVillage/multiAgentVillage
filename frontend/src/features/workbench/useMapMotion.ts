import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { AgentSummary, RunState } from '../../api/simulation';
import {
  advanceDisplayClock, isMoveVisible, moveEndOnDisplay, prepareDisplayTurn,
  startDisplayClock, syncDisplayClock, unfinishedArrival,
} from './map-motion';
import type { DisplayClock, DisplayMove, DisplayTurn } from './map-motion';

type AgentMotion = { current?: DisplayMove; arriving?: DisplayMove; turn?: DisplayTurn };

type MapFrame = {
  agents: AgentSummary[];
  timeMs: number;
  motions: ReadonlyMap<string, AgentMotion>;
};

function frameForSample(run: RunState, previous?: MapFrame): MapFrame {
  // Preserve the displayed endpoint if a late snapshot still shows the same move.
  const priorTime = previous?.timeMs ?? run.sim_time_ms;
  const timeMs = previous && hasMovement(previous) ? priorTime : Math.max(priorTime, run.sim_time_ms);
  const motions = new Map<string, AgentMotion>();
  for (const agent of run.agents) {
    const old = previous?.motions.get(agent.agent_id);
    const arriving = unfinishedArrival(old?.arriving, agent, run.sim_time_ms, timeMs)
      ?? unfinishedArrival(old?.current, agent, run.sim_time_ms, timeMs);
    const action = agent.action;
    if (action && old?.current?.action.action_id === action.action_id) {
      motions.set(agent.agent_id, { current: old.current, arriving, turn: old.turn });
    } else if (action) {
      const turn = prepareDisplayTurn(old?.current, action, timeMs);
      const startsOnDisplayMs = previous ? Math.max(
        action.started_at_ms, timeMs, arriving ? moveEndOnDisplay(arriving) : 0, turn?.endsOnDisplayMs ?? 0,
      ) : action.started_at_ms;
      motions.set(agent.agent_id, { current: { action, startsOnDisplayMs }, arriving, turn });
    } else if (arriving) {
      motions.set(agent.agent_id, { arriving });
    }
  }
  return { agents: run.agents, timeMs, motions };
}

function hasMovement(frame: MapFrame) {
  for (const { current, arriving, turn } of frame.motions.values()) {
    if ((turn && frame.timeMs < turn.endsOnDisplayMs)
        || isMoveVisible(arriving, frame.timeMs) || isMoveVisible(current, frame.timeMs)) return true;
  }
  return false;
}

export function useMapMotion(run: RunState, connected: boolean) {
  const [frame, setFrame] = useState(() => frameForSample(run));
  const currentFrame = useRef(frame);
  const clock = useRef<DisplayClock | null>(null);
  const running = run.status === 'RUNNING';

  useLayoutEffect(() => {
    if (!running) {
      clock.current = null;
      currentFrame.current = frameForSample(run);
      setFrame(currentFrame.current);
      return;
    }
    if (!connected) {
      // Keep the last shown pose while the socket and authoritative read reconnect.
      clock.current = null;
      return;
    }

    const sample = { simTimeMs: run.sim_time_ms, receivedAtMs: performance.now(), speed: run.sim_speed };
    const previous = currentFrame.current;
    const next = frameForSample(run, clock.current ? previous : undefined);
    clock.current = clock.current && hasMovement(previous) && hasMovement(next)
      ? syncDisplayClock(clock.current, sample)
      : startDisplayClock(sample, next.timeMs);
    currentFrame.current = next;
    setFrame(next);
  }, [run, running, connected]);

  const animating = running && connected && hasMovement(frame);
  useEffect(() => {
    if (!animating) return;
    let frameId: number;
    const animate = (now: number) => {
      if (!clock.current) return;
      clock.current = advanceDisplayClock(clock.current, now);
      const next = { ...currentFrame.current, timeMs: clock.current.timeMs };
      currentFrame.current = next;
      setFrame(next);
      if (hasMovement(next)) frameId = requestAnimationFrame(animate);
    };
    frameId = requestAnimationFrame(animate);
    return () => cancelAnimationFrame(frameId);
  }, [animating]);

  return frame;
}
