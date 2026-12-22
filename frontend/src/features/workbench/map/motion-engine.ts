import type { MapPublicView } from '../../../api/maps.ts';
import type { AgentSummary, DomainEvent, RunState } from '../../../api/simulation.ts';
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
import type { FacingDirection, ReplayDrive, ResolvedAgentPose, SpritePhase } from './types.ts';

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
  animTimeScale: number;
  activeRun?: RunState;
  activeEvents?: DomainEvent[];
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
const REPLAY_MAX_FRAME_DT_MS = 100;
const REPLAY_TICK_REPORT_INTERVAL_MS = 100;

/**
 * Framework-agnostic authoritative motion & freeze controller.
 * Supports both live 1x polling smoothing and deterministic zero-LLM replay.
 * Driven at 60fps by Phaser's update loop (zero React 60fps re-renders).
 */
export class CampusMotionEngine {
  private run: RunState | null = null;
  private connected = false;
  private selectedAgentId: string | undefined;
  private frame: MotionFrame | null = null;
  private clock: DisplayClock | null = null;
  private lastDirections = new Map<string, FacingDirection>();
  private mapId?: string;
  private furniture = new Map<string, FacingDirection>();
  private replayTimeMs = 0;
  private replayLastNowMs: number | null = null;
  private replayLastSeekVersion = -1;
  private replayLastReportedNowMs = 0;
  private replayRunId: string | null = null;

  setMap(map: MapPublicView | null): void {
    this.mapId = map?.map_id;
    this.furniture.clear();
    if (!map) return;
    for (const spot of map.spots) {
      for (const slot of spot.slots ?? []) {
        if (!slot.facing || !slot.kind || slot.kind === 'standing' || slot.kind === 'free') continue;
        const x = (slot.x + 0.5) * map.tile_size_px;
        const y = (slot.y + 0.5) * map.tile_size_px;
        this.furniture.set(`${spot.location_id}:${x}:${y}`, slot.facing);
      }
    }
  }

  private resolveFacing(
    poses: ResolvedAgentPose[], agents: AgentSummary[], mapId: RunState['map_id'], disconnected = false,
  ): void {
    const byId = new Map(agents.map(agent => [agent.agent_id, agent]));
    const positions = new Map(poses.map(pose => [pose.agentId, pose]));
    for (const pose of poses) {
      const agent = byId.get(pose.agentId)!;
      const frozen = disconnected && this.lastDirections.get(pose.agentId);
      if (frozen) {
        pose.direction = frozen;
      } else if (!pose.moving && !agent.action) {
        if (agent.location_id && agent.position && mapId === this.mapId) {
          const key = `${agent.location_id}:${pose.x}:${pose.y}`;
          pose.direction = this.furniture.get(key) ?? pose.direction;
        }
        const partner = pose.chattingWith && positions.get(pose.chattingWith);
        if (partner) {
          pose.direction = resolveDirection(partner.x - pose.x, partner.y - pose.y, pose.direction);
        }
      }
      this.lastDirections.set(pose.agentId, pose.direction);
    }
  }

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
    replayDrive?: ReplayDrive,
  ): MotionStepResult {
    if (replayDrive) {
      return this.stepReplay(nowMs, replayDrive);
    }

    const run = this.run;
    const frame = this.frame;
    if (!run || !frame) {
      return { displayTimeMs: 0, frozen: true, hasMovement: false, poses: [], animTimeScale: 1 };
    }

    const frozen = run.status !== 'RUNNING' || !this.connected;
    if (!frozen && this.clock) {
      this.clock = advanceDisplayClock(this.clock, nowMs);
      this.frame = { ...frame, timeMs: this.clock.timeMs };
    }

    const activeFrame = this.frame!;
    const timeMs = activeFrame.timeMs;
    const locationsById = new Map(run.locations.map((loc) => [loc.location_id, loc.position]));
    const poses: ResolvedAgentPose[] = [];

    for (const agent of activeFrame.agents) {
      const motion = activeFrame.motions.get(agent.agent_id);
      const action = isMoveVisible(motion?.arriving, timeMs) ? motion?.arriving : motion?.current;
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
      if (!trackedPose && run.status !== 'RUNNING') {
        // Restore 4-way facing from the active paused/stopped move leg without overwriting authoritative (x, y).
        const pausedAction = action?.action ?? agent.action;
        if (pausedAction) {
          const inferredPose = movePose(pausedAction, timeMs, fallbackDir);
          if (inferredPose) {
            direction = inferredPose.direction;
          }
        }
      }

      poses.push({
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

    this.resolveFacing(poses, activeFrame.agents, run.map_id, !this.connected);

    return {
      displayTimeMs: timeMs,
      frozen,
      hasMovement: hasMovement(activeFrame),
      poses,
      animTimeScale: 1,
    };
  }

  private stepReplay(nowMs: number, drive: ReplayDrive): MotionStepResult {
    const runId = this.run?.run_id ?? null;
    if (runId !== this.replayRunId) {
      this.replayRunId = runId;
      this.lastDirections.clear();
      this.replayLastSeekVersion = -1;
      this.replayLastNowMs = null;
      this.replayLastReportedNowMs = 0;
    }

    if (drive.seekVersion !== this.replayLastSeekVersion) {
      // A later movement must not determine an earlier stationary character's facing.
      this.lastDirections.clear();
      this.replayLastSeekVersion = drive.seekVersion;
      this.replayTimeMs = Math.max(0, Math.min(drive.targetTimeMs, drive.durationMs));
      this.replayLastNowMs = nowMs;
    } else if (drive.playing) {
      if (this.replayLastNowMs !== null && nowMs > this.replayLastNowMs) {
        const dt = Math.min(REPLAY_MAX_FRAME_DT_MS, nowMs - this.replayLastNowMs);
        this.replayTimeMs = Math.min(drive.durationMs, this.replayTimeMs + dt * drive.speed);
      }
      this.replayLastNowMs = nowMs;
    } else {
      this.replayLastNowMs = null;
    }

    const sample = drive.projectAt(this.replayTimeMs);
    if (!sample) {
      return { displayTimeMs: this.replayTimeMs, frozen: true, hasMovement: false, poses: [], animTimeScale: 1 };
    }

    const activeRun = sample.run;
    const timeMs = sample.timeMs;
    const ended = drive.playing && timeMs >= drive.durationMs;
    if (ended || (drive.playing && nowMs - this.replayLastReportedNowMs >= REPLAY_TICK_REPORT_INTERVAL_MS)) {
      this.replayLastReportedNowMs = nowMs;
      drive.onTick(timeMs, sample.seq, ended);
    }

    const frozen = !drive.playing || ended;
    const locationsById = new Map(activeRun.locations.map((loc) => [loc.location_id, loc.position]));
    const poses: ResolvedAgentPose[] = [];
    let anyMoving = false;

    for (const agent of activeRun.agents) {
      const action = agent.action;
      const moving = Boolean(action && timeMs >= action.started_at_ms && timeMs < action.ends_at_ms);
      if (moving) anyMoving = true;
      const fallbackDir = this.lastDirections.get(agent.agent_id) ?? 'down';
      const trackedPose = action ? movePose(action, timeMs, fallbackDir) : undefined;
      const fallbackPos = agent.position ?? (agent.location_id ? locationsById.get(agent.location_id) : undefined);
      const x = trackedPose?.x ?? fallbackPos?.x;
      const y = trackedPose?.y ?? fallbackPos?.y;
      if (x === undefined || y === undefined) continue;

      const direction = trackedPose?.direction ?? fallbackDir;

      const phase: SpritePhase = activeRun.status === 'FINISHED' && !agent.location_id && !moving
        ? 'stopped'
        : moving
          ? (frozen ? 'paused' : 'moving')
          : 'idle';

      poses.push({
        agentId: agent.agent_id,
        name: agent.name,
        spriteKey: agent.sprite_key ?? 'default',
        x,
        y,
        direction,
        phase,
        moving,
        actionId: action?.action_id ?? null,
        emoji: agent.emoji ?? null,
        activityDescription: agent.activity_description ?? null,
        chattingWith: agent.chatting_with ?? null,
        tier: agent.tier ?? 'core',
        selected: agent.agent_id === this.selectedAgentId,
      });
    }

    this.resolveFacing(poses, activeRun.agents, activeRun.map_id);

    return {
      displayTimeMs: timeMs,
      frozen,
      hasMovement: anyMoving,
      poses,
      animTimeScale: Math.max(0.5, Math.min(3, drive.speed)),
      activeRun,
      activeEvents: sample.events,
    };
  }
}
