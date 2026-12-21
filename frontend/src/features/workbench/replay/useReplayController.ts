import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  getReplayAgent,
  getReplayMeta,
  getReplayState,
  listReplayEvents,
} from '../../../api/simulation';
import type {
  AgentDetail,
  DomainEvent,
  ReplayMeta,
  RunState,
} from '../../../api/simulation';
import type { ReplayDrive, ReplayFrameSample } from '../map/types';
import {
  REPLAY_FULL_CLIENT_EVENT_LIMIT,
  ReplayTimelineStore,
} from './replay-projector';

export type ReplaySpeed = 0.5 | 1 | 2 | 4 | 8;
export const REPLAY_SPEEDS: readonly ReplaySpeed[] = [0.5, 1, 2, 4, 8];
const REPLAY_PAGE_LIMIT = 1_000;
const REMOTE_BUBBLE_LOOKBACK_EVENTS = 120;

export interface ReplayControllerState {
  meta: ReplayMeta | undefined;
  metaLoading: boolean;
  metaError: Error | null;
  refetchMeta: () => void;
  run: RunState | undefined;
  visibleEvents: DomainEvent[];
  allLoadedEvents: DomainEvent[];
  isPlaying: boolean;
  speed: ReplaySpeed;
  currentTimeMs: number;
  currentSeq: number;
  durationMs: number;
  totalSeq: number;
  loadedEventsCount: number;
  fullyLoaded: boolean;
  loadError: string | null;
  remoteOnlyMode: boolean;
  isSeekingRemote: boolean;
  replayDrive: ReplayDrive | undefined;
  selectedAgentDetail: AgentDetail | undefined;
  selectedAgentLoading: boolean;
  play: () => void;
  pause: () => void;
  togglePlay: () => void;
  setSpeed: (speed: ReplaySpeed) => void;
  seekToTime: (timeMs: number) => void;
  seekToEvent: (event: DomainEvent) => void;
  stepBy: (deltaMs: number) => void;
  restart: () => void;
}

export function useReplayController(
  runId: string,
  enabled: boolean,
  selectedAgentId?: string,
): ReplayControllerState {
  const metaQuery = useQuery({
    queryKey: ['replay-meta', runId],
    queryFn: ({ signal }) => getReplayMeta(runId, signal),
    enabled,
    staleTime: Number.POSITIVE_INFINITY,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: 1,
  });

  const meta = metaQuery.data;
  const storeRef = useRef<ReplayTimelineStore | null>(null);
  const fullyLoadedRef = useRef(false);
  const remoteSampleRef = useRef<ReplayFrameSample | null>(null);
  const remoteAbortRef = useRef<AbortController | null>(null);
  const currentTimeRef = useRef(0);
  const currentSeqRef = useRef(0);
  const pinnedSeqRef = useRef<number | null>(null);
  const pinnedTimeRef = useRef(0);

  const [isPlaying, setIsPlaying] = useState(false);
  const [speed, setSpeedState] = useState<ReplaySpeed>(1);
  const [currentTimeMs, setCurrentTimeMs] = useState(0);
  const [currentSeq, setCurrentSeq] = useState(0);
  const [pinnedSeq, setPinnedSeq] = useState<number | null>(null);
  const [seekVersion, setSeekVersion] = useState(0);
  const [targetTimeMs, setTargetTimeMs] = useState(0);
  const [loadedEventsCount, setLoadedEventsCount] = useState(0);
  const [fullyLoaded, setFullyLoaded] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [isSeekingRemote, setIsSeekingRemote] = useState(false);
  const [remoteSample, setRemoteSample] = useState<ReplayFrameSample | null>(null);
  const [agentQuerySeq, setAgentQuerySeq] = useState(0);
  const [agentQueryTimeMs, setAgentQueryTimeMs] = useState(0);

  // Reset store and playback state whenever runId, enabled, or fresh meta arrives.
  useEffect(() => {
    remoteAbortRef.current?.abort();
    remoteAbortRef.current = null;
    remoteSampleRef.current = null;
    setRemoteSample(null);
    setIsSeekingRemote(false);
    setIsPlaying(false);
    setCurrentTimeMs(0);
    setCurrentSeq(0);
    setPinnedSeq(null);
    pinnedSeqRef.current = null;
    pinnedTimeRef.current = 0;
    setTargetTimeMs(0);
    setAgentQuerySeq(0);
    setAgentQueryTimeMs(0);
    currentTimeRef.current = 0;
    currentSeqRef.current = 0;
    setLoadedEventsCount(0);
    setLoadError(null);

    if (!enabled || !meta) {
      storeRef.current = null;
      fullyLoadedRef.current = false;
      setFullyLoaded(false);
      return;
    }

    const store = new ReplayTimelineStore(meta);
    storeRef.current = store;
    const isEmpty = meta.total_seq === 0;
    fullyLoadedRef.current = isEmpty;
    setFullyLoaded(isEmpty);
    setSeekVersion((v) => v + 1);
  }, [enabled, meta, runId]);

  const remoteOnlyMode = Boolean(meta && meta.total_seq > REPLAY_FULL_CLIENT_EVENT_LIMIT);

  // Progressive chunked loading (<=1000 events/page) for runs within client memory budget.
  useEffect(() => {
    if (!enabled || !meta || meta.total_seq === 0 || remoteOnlyMode) return;
    const store = storeRef.current;
    if (!store) return;

    const controller = new AbortController();
    let cancelled = false;

    async function loadAllPages() {
      let afterSeq = 0;
      const toSeq = meta!.total_seq;
      try {
        while (!cancelled && afterSeq < toSeq) {
          const page = await listReplayEvents(runId, afterSeq, REPLAY_PAGE_LIMIT, toSeq, controller.signal);
          if (cancelled) return;
          store!.appendEvents(page.items);
          setLoadedEventsCount(store!.loadedCount);
          if (!page.has_more || page.items.length === 0 || page.next_seq <= afterSeq) {
            break;
          }
          afterSeq = page.next_seq;
        }
        if (!cancelled) {
          fullyLoadedRef.current = true;
          setFullyLoaded(true);
          // Clear any temporary remote sample once local timeline covers current position.
          if (remoteSampleRef.current) {
            remoteSampleRef.current = null;
            setRemoteSample(null);
          }
        }
      } catch (err: unknown) {
        if (cancelled || controller.signal.aborted) return;
        setLoadError(err instanceof Error ? err.message : '历史事件加载失败');
      }
    }

    void loadAllPages();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [enabled, meta, remoteOnlyMode, runId]);

  const fetchRemoteStateAt = useCallback((desiredTimeMs: number, desiredSeq?: number) => {
    if (!meta) return;
    remoteAbortRef.current?.abort();
    const controller = new AbortController();
    remoteAbortRef.current = controller;
    setIsSeekingRemote(true);

    const clamped = Math.max(0, Math.min(desiredTimeMs, meta.duration_ms));
    const params = desiredSeq !== undefined
      ? { seq: Math.min(desiredSeq, meta.total_seq), sim_time_ms: clamped }
      : { sim_time_ms: clamped };

    void (async () => {
      try {
        const res = await getReplayState(runId, params, controller.signal);
        if (controller.signal.aborted) return;
        const windowStart = Math.max(0, res.seq - REMOTE_BUBBLE_LOOKBACK_EVENTS);
        let events: DomainEvent[] = [];
        if (res.seq > 0) {
          const evPage = await listReplayEvents(
            runId,
            windowStart,
            REMOTE_BUBBLE_LOOKBACK_EVENTS + 10,
            res.seq,
            controller.signal,
          );
          if (controller.signal.aborted) return;
          events = evPage.items;
        }
        const sample: ReplayFrameSample = {
          run: res.state,
          events,
          timeMs: res.sim_time_ms,
          seq: res.seq,
        };
        remoteSampleRef.current = sample;
        setRemoteSample(sample);
        currentTimeRef.current = res.sim_time_ms;
        currentSeqRef.current = res.seq;
        setCurrentTimeMs(res.sim_time_ms);
        setCurrentSeq(res.seq);
        setTargetTimeMs(res.sim_time_ms);
        setAgentQuerySeq(res.seq);
        setAgentQueryTimeMs(res.sim_time_ms);
        setSeekVersion((v) => v + 1);
      } catch (err: unknown) {
        if (controller.signal.aborted) return;
        setLoadError(err instanceof Error ? err.message : '回放跳点加载失败');
      } finally {
        if (!controller.signal.aborted) {
          setIsSeekingRemote(false);
        }
      }
    })();
  }, [meta, runId]);

  const clearPinnedSeq = useCallback(() => {
    pinnedSeqRef.current = null;
    pinnedTimeRef.current = 0;
    setPinnedSeq(null);
  }, []);

  const seekToTime = useCallback((timeMs: number) => {
    if (!meta) return;
    clearPinnedSeq();
    const clamped = Math.max(0, Math.min(Math.floor(timeMs), meta.duration_ms));
    const store = storeRef.current;

    if (store && store.hasCoverageForTime(clamped, fullyLoadedRef.current)) {
      remoteAbortRef.current?.abort();
      remoteSampleRef.current = null;
      setRemoteSample(null);
      setIsSeekingRemote(false);
      const projected = store.projectAtTime(clamped);
      currentTimeRef.current = projected.timeMs;
      currentSeqRef.current = projected.seq;
      setCurrentTimeMs(projected.timeMs);
      setCurrentSeq(projected.seq);
      setTargetTimeMs(projected.timeMs);
      setAgentQuerySeq(projected.seq);
      setAgentQueryTimeMs(projected.timeMs);
      setSeekVersion((v) => v + 1);
      return;
    }

    // Out of local loaded coverage (either still streaming or >20,000 events) -> authoritative backend seek.
    setIsPlaying(false);
    setCurrentTimeMs(clamped);
    setTargetTimeMs(clamped);
    fetchRemoteStateAt(clamped);
  }, [clearPinnedSeq, fetchRemoteStateAt, meta]);

  const seekToEvent = useCallback((event: DomainEvent) => {
    if (!meta) return;
    setIsPlaying(false);
    const store = storeRef.current;
    if (store && !store.exceedsClientBudget && event.seq <= store.loadedMaxSeq) {
      remoteAbortRef.current?.abort();
      remoteSampleRef.current = null;
      setRemoteSample(null);
      setIsSeekingRemote(false);
      const projected = store.projectAtSeq(event.seq, event.sim_time_ms);
      pinnedSeqRef.current = projected.seq;
      pinnedTimeRef.current = projected.timeMs;
      setPinnedSeq(projected.seq);
      currentTimeRef.current = projected.timeMs;
      currentSeqRef.current = projected.seq;
      setCurrentTimeMs(projected.timeMs);
      setCurrentSeq(projected.seq);
      setTargetTimeMs(projected.timeMs);
      setAgentQuerySeq(projected.seq);
      setAgentQueryTimeMs(projected.timeMs);
      setSeekVersion((v) => v + 1);
      return;
    }
    clearPinnedSeq();
    fetchRemoteStateAt(event.sim_time_ms, event.seq);
  }, [clearPinnedSeq, fetchRemoteStateAt, meta]);

  const play = useCallback(() => {
    if (!meta || remoteOnlyMode) return;
    clearPinnedSeq();
    if (currentTimeRef.current >= meta.duration_ms && meta.duration_ms > 0) {
      seekToTime(0);
    }
    setIsPlaying(true);
  }, [clearPinnedSeq, meta, remoteOnlyMode, seekToTime]);

  const pause = useCallback(() => {
    setIsPlaying(false);
    setAgentQuerySeq(currentSeqRef.current);
    setAgentQueryTimeMs(currentTimeRef.current);
  }, []);

  const togglePlay = useCallback(() => {
    if (isPlaying) {
      setIsPlaying(false);
      setAgentQuerySeq(currentSeqRef.current);
      setAgentQueryTimeMs(currentTimeRef.current);
      return;
    }
    if (!meta || remoteOnlyMode) return;
    clearPinnedSeq();
    if (currentTimeRef.current >= meta.duration_ms && meta.duration_ms > 0) {
      seekToTime(0);
    }
    setIsPlaying(true);
  }, [clearPinnedSeq, isPlaying, meta, remoteOnlyMode, seekToTime]);

  const setSpeed = useCallback((next: ReplaySpeed) => {
    setSpeedState(next);
  }, []);

  const stepBy = useCallback((deltaMs: number) => {
    seekToTime(currentTimeRef.current + deltaMs);
  }, [seekToTime]);

  const restart = useCallback(() => {
    seekToTime(0);
    if (meta && !remoteOnlyMode && meta.duration_ms > 0) {
      setIsPlaying(true);
    }
  }, [meta, remoteOnlyMode, seekToTime]);

  // Keyboard shortcut: Space toggles Play/Pause outside form inputs & buttons.
  useEffect(() => {
    if (!enabled || !meta) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || event.repeat) return;
      const target = event.target as HTMLElement | null;
      if (target) {
        const tag = target.tagName;
        if (
          tag === 'INPUT'
          || tag === 'TEXTAREA'
          || tag === 'SELECT'
          || tag === 'BUTTON'
          || target.isContentEditable
        ) {
          return;
        }
      }
      event.preventDefault();
      togglePlay();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [enabled, meta, togglePlay]);

  const effectiveAgentId = selectedAgentId
    ?? meta?.initial_state.agents.find((agent) => agent.name === '陈宇')?.agent_id
    ?? meta?.initial_state.agents[0]?.agent_id;

  // Sync historical agent detail immediately while paused or switching agents.
  useEffect(() => {
    if (!enabled || !meta || !effectiveAgentId || isPlaying) return;
    setAgentQuerySeq(currentSeq);
    setAgentQueryTimeMs(currentTimeMs);
  }, [currentSeq, currentTimeMs, effectiveAgentId, enabled, isPlaying, meta]);

  // Throttle historical agent-detail queries while playing so memories update smoothly
  // without being starved by 100ms playback ticks or flooding the backend.
  useEffect(() => {
    if (!enabled || !meta || !effectiveAgentId || !isPlaying) return;
    let lastSyncedSeq = currentSeqRef.current;
    setAgentQuerySeq(lastSyncedSeq);
    setAgentQueryTimeMs(currentTimeRef.current);
    const timer = window.setInterval(() => {
      const nextSeq = currentSeqRef.current;
      if (nextSeq === lastSyncedSeq) return;
      lastSyncedSeq = nextSeq;
      setAgentQuerySeq(nextSeq);
      setAgentQueryTimeMs(currentTimeRef.current);
    }, 600);
    return () => window.clearInterval(timer);
  }, [effectiveAgentId, enabled, isPlaying, meta]);

  const agentQuery = useQuery({
    queryKey: ['replay-agent', runId, effectiveAgentId, agentQuerySeq],
    queryFn: ({ signal }) => getReplayAgent(runId, effectiveAgentId!, agentQuerySeq, agentQueryTimeMs, signal),
    enabled: Boolean(enabled && meta && effectiveAgentId),
    staleTime: 30_000,
    // A backward seek must never retain a later agent memory while refetching.
    refetchOnWindowFocus: false,
  });

  const handleEngineTick = useCallback((timeMs: number, seq: number, ended: boolean) => {
    if (pinnedSeqRef.current !== null && Math.floor(timeMs) !== Math.floor(pinnedTimeRef.current)) {
      pinnedSeqRef.current = null;
      pinnedTimeRef.current = 0;
      setPinnedSeq(null);
    }
    currentTimeRef.current = timeMs;
    currentSeqRef.current = seq;
    setCurrentTimeMs(timeMs);
    setCurrentSeq(seq);
    if (ended) {
      setIsPlaying(false);
      setAgentQuerySeq(seq);
      setAgentQueryTimeMs(timeMs);
    }
  }, []);

  const projectAt = useCallback((timeMs: number): ReplayFrameSample | null => {
    const store = storeRef.current;
    if (store && store.hasCoverageForTime(timeMs, fullyLoadedRef.current)) {
      const pinned = pinnedSeqRef.current;
      const frame = pinned !== null && Math.floor(timeMs) === Math.floor(pinnedTimeRef.current)
        ? store.projectAtSeq(pinned, timeMs)
        : store.projectAtTime(timeMs);
      return {
        run: frame.run,
        events: frame.visibleEvents,
        timeMs: frame.timeMs,
        seq: frame.seq,
      };
    }
    if (remoteSampleRef.current) {
      return remoteSampleRef.current;
    }
    if (!meta) return null;
    return {
      run: meta.initial_state,
      events: [],
      timeMs: 0,
      seq: 0,
    };
  }, [meta]);

  const replayDrive = useMemo<ReplayDrive | undefined>(() => {
    if (!enabled || !meta) return undefined;
    return {
      playing: isPlaying && !remoteOnlyMode && !isSeekingRemote,
      speed,
      durationMs: meta.duration_ms,
      targetTimeMs,
      seekVersion,
      projectAt,
      onTick: handleEngineTick,
    };
  }, [
    enabled,
    handleEngineTick,
    isPlaying,
    isSeekingRemote,
    meta,
    projectAt,
    remoteOnlyMode,
    seekVersion,
    speed,
    targetTimeMs,
  ]);

  // Compute React-side projected run & visible events for side panels & timeline.
  const currentSample = useMemo<ReplayFrameSample | null>(() => {
    if (!enabled || !meta) return null;
    if (remoteSample) return remoteSample;
    const store = storeRef.current;
    if (store && store.hasCoverageForTime(currentTimeMs, fullyLoaded)) {
      const frame = pinnedSeq !== null
        ? store.projectAtSeq(pinnedSeq, currentTimeMs)
        : store.projectAtTime(currentTimeMs);
      return {
        run: frame.run,
        events: frame.visibleEvents,
        timeMs: frame.timeMs,
        seq: frame.seq,
      };
    }
    return {
      run: meta.initial_state,
      events: [],
      timeMs: currentTimeMs,
      seq: currentSeq,
    };
    // Re-evaluate as pages arrive too (loadedEventsCount).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentSeq, currentTimeMs, enabled, fullyLoaded, loadedEventsCount, meta, pinnedSeq, remoteSample]);

  const allLoadedEvents = useMemo<DomainEvent[]>(() => {
    if (!enabled || !meta) return [];
    const store = storeRef.current;
    if (!store || store.loadedCount === 0) return currentSample?.events ?? [];
    return store.allEvents();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentSample?.events, enabled, loadedEventsCount, meta]);

  return {
    meta,
    metaLoading: metaQuery.isPending,
    metaError: metaQuery.error,
    refetchMeta: () => { void metaQuery.refetch(); },
    run: currentSample?.run,
    visibleEvents: currentSample?.events ?? [],
    allLoadedEvents,
    isPlaying,
    speed,
    currentTimeMs,
    currentSeq,
    durationMs: meta?.duration_ms ?? 0,
    totalSeq: meta?.total_seq ?? 0,
    loadedEventsCount,
    fullyLoaded,
    loadError,
    remoteOnlyMode,
    isSeekingRemote,
    replayDrive,
    selectedAgentDetail: agentQuerySeq <= currentSeq && agentQueryTimeMs <= currentTimeMs
      ? agentQuery.data : undefined,
    selectedAgentLoading: agentQuery.isPending,
    play,
    pause,
    togglePlay,
    setSpeed,
    seekToTime,
    seekToEvent,
    stepBy,
    restart,
  };
}
