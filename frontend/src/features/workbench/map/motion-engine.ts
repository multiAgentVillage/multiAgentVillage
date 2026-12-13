import type { AgentSummary, RunState } from '../../../api/simulation.ts';
import {
  advanceDisplayClock,
  displayTurnPose,
  isMoveVisible,
  moveEndOnDisplay,
  movePose,
  moveTime,
  prepareDisplayTurn,
  resolveDirection,
  startDisplayClock,
  syncDisplayClock,
  unfinishedArrival,
} from '../map-motion.ts';
import type { DisplayClock, DisplayMove, DisplayTurn } from '../map-motion.ts';
import type { FacingDirection, ResolvedAgentPose, SpritePhase } from './types.ts';

type AgentMotion = { current?: DisplayMove; arriving?: DisplayMove; turn?: DisplayTurn };

interface MotionFrame {
  runId: string;
  agents: AgentSummary[];
  timeMs: number;
  motions: ReadonlyMap<string, AgentMotion>;
}

export interface MotionStepResult {
  displayTimeMs: number;
  frozen: boolean;
  hasMovement: boolean;
  poses: ResolvedAgentPose[];
}

function hasMovement(frame: MotionFrame): boolean {
  for (const { current, arriving, turn } of frame.motions.values()) {
    if ((turn && frame.timeMs < turn.endsOnDisplayMs)
      || isMoveVisible(arriving, frame.timeMs)
      || isMoveVisible(current, frame.timeMs)) {
      return true;
    }
  }
  return false;
}

function frameForSample(run: RunState, previous?: MotionFrame): MotionFrame {
  const sameRun = previous?.runId === run.run_id ? previous : undefined;
  const priorTime = sameRun?.timeMs ?? run.sim_time_ms;
  const timeMs = sameRun && hasMovement(sameRun) ? priorTime : Math.max(priorTime, run.sim_time_ms);
  const motions = new Map<string, AgentMotion>();
  for (const agent of run.agents) {
    const old = sameRun?.motions.get(agent.agent_id);
    const arriving = unfinishedArrival(old?.arriving, agent, run.sim_time_ms, timeMs)
      ?? unfinishedArrival(old?.current, agent, run.sim_time_ms, timeMs);
    const action = agent.action;
    if (action && old?.current?.action.action_id === action.action_id) {
      motions.set(agent.agent_id, { current: old.current, arriving, turn: old.turn });
    } else if (action) {
      const turn = prepareDisplayTurn(old?.current, action, timeMs);
      const startsOnDisplayMs = sameRun ? Math.max(
        action.started_at_ms,
        timeMs,
        arriving ? moveEndOnDisplay(arriving) : 0,
        turn?.endsOnDisplayMs ?? 0,
      ) : action.started_at_ms;
      motions.set(agent.agent_id, { current: { action, startsOnDisplayMs }, arriving, turn });
    } else if (arriving) {
      motions.set(agent.agent_id, { arriving });
    }
  }
  return { runId: run.run_id, agents: run.agents, timeMs, motions };
}

function computeSpritePhase(
  locationId: string | null,
  moving: boolean,
  status: RunState['status'],
  connected: boolean,
): SpritePhase {
  if (status === 'FINISHED' && !locationId) return 'stopped';
  if (!moving) return 'idle';
  if (!connected) return 'disconnected';
  if (status === 'PAUSED') return 'paused';
  return status === 'RUNNING' ? 'moving' : 'idle';
}

const CLOCK_RESYNC_JUMP_MS = 5_000;

/**
 * Framework-agnostic authoritative motion & freeze controller.
 * Driven at 60fps by Phaser's update loop (zero React 60fps re-renders).
 */
export class CampusMotionEngine {
  private run: RunState | null = null;
  private connected = false;
  private selectedAgentId: string | undefined;
  private frame: MotionFrame | null = null;
  private clock: DisplayClock | null = null;
  private lastDirections = new Map<string, FacingDirection>();

  syncSnapshot(run: RunState, connected: boolean, nowMs: number, selectedAgentId?: string): void {
    const runChanged = this.run?.run_id !== run.run_id;
    this.run = run;
    this.connected = connected;
    this.selectedAgentId = selectedAgentId;

    if (runChanged) {
      this.lastDirections.clear();
      this.frame = null;
      this.clock = null;
    }

    if (run.status !== 'RUNNING') {
      // Authoritative freeze on DRAFT/READY/PAUSED/FINISHED/FAILED.
      this.clock = null;
      this.frame = frameForSample(run);
      return;
    }

    if (!connected) {
      // Keep the last shown pose and display clock frozen while disconnected.
      this.clock = null;
      if (!this.frame) {
        this.frame = frameForSample(run);
      }
      return;
    }

    const sample = { simTimeMs: run.sim_time_ms, receivedAtMs: nowMs, speed: run.sim_speed };
    const previous = this.frame ?? undefined;
    const next = frameForSample(run, this.clock ? previous : undefined);
    const largeDrift = this.clock ? Math.abs(run.sim_time_ms - this.clock.timeMs) > CLOCK_RESYNC_JUMP_MS : false;

    if (this.clock && previous && !largeDrift) {
      this.clock = syncDisplayClock(this.clock, sample);
      // Preserve smooth monotonic display time when clock is already tracking.
      next.timeMs = Math.max(this.clock.timeMs, next.timeMs);
    } else {
      this.clock = startDisplayClock(sample, next.timeMs);
    }

    this.frame = next;
  }

  setSelectedAgent(selectedAgentId?: string): void {
    this.selectedAgentId = selectedAgentId;
  }

  getDisplayTimeMs(): number {
    return this.frame?.timeMs ?? this.run?.sim_time_ms ?? 0;
  }

  isFrozen(): boolean {
    return !this.run || this.run.status !== 'RUNNING' || !this.connected;
  }

  step(
    nowMs: number,
    emojiOverrides?: ReadonlyMap<string, string>,
    activityOverrides?: ReadonlyMap<string, string>,
  ): MotionStepResult {
    const run = this.run;
    const frame = this.frame;
    if (!run || !frame) {
      return { displayTimeMs: 0, frozen: true, hasMovement: false, poses: [] };
    }

    const frozen = run.status !== 'RUNNING' || !this.connected;
    if (!frozen && this.clock) {
      this.clock = advanceDisplayClock(this.clock, nowMs);
      this.frame = { ...frame, timeMs: this.clock.timeMs };
    }

    const activeFrame = this.frame!;
    const timeMs = activeFrame.timeMs;
    const locationsById = new Map(run.locations.map((loc) => [loc.location_id, loc.position]));
    const unresolvedPoses: ResolvedAgentPose[] = [];
    const positionByAgentId = new Map<string, { x: number; y: number }>();

    for (const agent of activeFrame.agents) {
      const motion = activeFrame.motions.get(agent.agent_id);
      const action = isMoveVisible(motion?.arriving, timeMs) ? motion.arriving : motion?.current;
      const turn = motion?.turn && timeMs < motion.turn.endsOnDisplayMs ? motion.turn : undefined;
      const moving = Boolean(turn) || isMoveVisible(action, timeMs);
      const phase = computeSpritePhase(agent.location_id, moving, run.status, this.connected);
      const fallbackDir = this.lastDirections.get(agent.agent_id) ?? 'down';

      let trackedPose;
      if (run.status === 'RUNNING') {
        if (turn) trackedPose = displayTurnPose(turn, timeMs, fallbackDir);
        else if (action) trackedPose = movePose(action.action, moveTime(action, timeMs), fallbackDir);
      }

      const fallbackPos = agent.position ?? (agent.location_id ? locationsById.get(agent.location_id) : undefined);
      const x = trackedPose?.x ?? fallbackPos?.x;
      const y = trackedPose?.y ?? fallbackPos?.y;
      if (x === undefined || y === undefined) continue;

      let direction = trackedPose?.direction ?? fallbackDir;
      if (trackedPose) {
        this.lastDirections.set(agent.agent_id, direction);
      } else if (run.status !== 'RUNNING') {
        // Restore 4-way facing from the active paused/stopped move leg without overwriting authoritative (x, y).
        const pausedAction = action?.action ?? agent.action;
        if (pausedAction) {
          const inferredPose = movePose(pausedAction, timeMs, fallbackDir);
          if (inferredPose) {
            direction = inferredPose.direction;
            this.lastDirections.set(agent.agent_id, direction);
          }
        }
      }

      positionByAgentId.set(agent.agent_id, { x, y });
      unresolvedPoses.push({
        agentId: agent.agent_id,
        name: agent.name,
        spriteKey: agent.sprite_key ?? 'default',
        x,
        y,
        direction,
        phase,
        moving,
        actionId: agent.action?.action_id ?? null,
        emoji: emojiOverrides?.get(agent.agent_id) ?? agent.emoji ?? null,
        activityDescription: activityOverrides?.get(agent.agent_id) ?? agent.activity_description ?? null,
        chattingWith: agent.chatting_with ?? null,
        tier: agent.tier ?? 'core',
        selected: agent.agent_id === this.selectedAgentId,
      });
    }

    // Face conversation partner gently while idle and chatting.
    const poses = unresolvedPoses.map((pose) => {
      if (pose.moving || !pose.chattingWith) return pose;
      const partner = positionByAgentId.get(pose.chattingWith);
      if (!partner) return pose;
      const facing = resolveDirection(partner.x - pose.x, partner.y - pose.y, pose.direction);
      this.lastDirections.set(pose.agentId, facing);
      return { ...pose, direction: facing };
    });

    return {
      displayTimeMs: timeMs,
      frozen,
      hasMovement: hasMovement(activeFrame),
      poses,
    };
  }
}
