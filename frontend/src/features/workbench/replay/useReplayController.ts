import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError } from '../../../api/client';
import {
  getReplayAgent,
  getReplayMeta,
  getReplayState,
  listReplayEvents,
} from '../../../api/simulation';
import type {
  AgentDetail,
  AgentScheduleItem,
  DomainEvent,
  ReplayMeta,
  RunState,
} from '../../../api/simulation';
import type { ReplayDrive, ReplayFrameSample } from '../map/types';
import {
  REPLAY_FULL_CLIENT_EVENT_LIMIT,
  ReplayTimelineStore,
} from './replay-projector';
import { AGENT_DETAIL_DEBOUNCE_MS, clampReplayTimeMs } from './scrub-control';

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
  isScrubbing: boolean;
  replayDrive: ReplayDrive | undefined;
  selectedAgentDetail: AgentDetail | undefined;
  selectedAgentSchedule: AgentScheduleItem[] | undefined;
  selectedAgentLoading: boolean;
  selectedAgentUnavailable: boolean;
  canPreviewLocally: (timeMs: number) => boolean;
  play: () => void;
  pause: () => void;
  togglePlay: () => void;
  setSpeed: (speed: ReplaySpeed) => void;
  seekToTime: (timeMs: number, options?: { scrubbing?: boolean }) => void;
  seekToEvent: (event: DomainEvent) => void;
  stepBy: (deltaMs: number) => void;
  restart: () => void;
}

export function useReplayController(
  runId: string,
  enabled: boolean,
  selectedAgentId?: string,
  agentDetailMode: 'none' | 'schedule' | 'memory' = 'memory',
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
  const remoteRequestSeqRef = useRef(0);
  const currentTimeRef = useRef(0);
  const currentSeqRef = useRef(0);
  const pinnedSeqRef = useRef<number | null>(null);
  const pinnedTimeRef = useRef(0);

  const [isPlaying, setIsPlaying] = useState(false);
  const [isScrubbing, setIsScrubbing] = useState(false);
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
  const [retainedAgentDetail, setRetainedAgentDetail] = useState<{
    runId: string;
    agentId: string;
    seq: number;
    timeMs: number;
    data: AgentDetail;
  } | null>(null);
  const [agentEndpointMissing, setAgentEndpointMissing] = useState(false);

  // Reset store and playback state whenever runId, enabled, or fresh meta arrives.
  useEffect(() => {
    remoteRequestSeqRef.current += 1;
    remoteAbortRef.current?.abort();
    remoteAbortRef.current = null;
    remoteSampleRef.current = null;
    setRemoteSample(null);
    setIsSeekingRemote(false);
    setIsScrubbing(false);
    setIsPlaying(false);
    setCurrentTimeMs(0);
    setCurrentSeq(0);
    setPinnedSeq(null);
    pinnedSeqRef.current = null;
    pinnedTimeRef.current = 0;
    setTargetTimeMs(0);
    setAgentQuerySeq(0);
    setAgentQueryTimeMs(0);
    setRetainedAgentDetail(null);
    setAgentEndpointMissing(false);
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

  useEffect(()=>()=>remoteAbortRef.current?.abort(),[enabled,meta,runId]);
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
    const reqId = ++remoteRequestSeqRef.current;
    remoteAbortRef.current?.abort();
    const controller = new AbortController();
    remoteAbortRef.current = controller;
    const clamped = clampReplayTimeMs(desiredTimeMs, meta.duration_ms);
    setIsSeekingRemote(true);
    setLoadError(null);
    setIsPlaying(false);
    // Keep the requested target timestamp anchored instead of resetting to 0 while seeking.
    currentTimeRef.current = clamped;
    setCurrentTimeMs(clamped);
    setTargetTimeMs(clamped);

    const params = desiredSeq !== undefined
      ? { seq: Math.min(desiredSeq, meta.total_seq), sim_time_ms: clamped }
      : { sim_time_ms: clamped };

    void (async () => {
      try {
        const res = await getReplayState(runId, params, controller.signal);
        if (controller.signal.aborted || reqId !== remoteRequestSeqRef.current) return;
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
          if (controller.signal.aborted || reqId !== remoteRequestSeqRef.current) return;
          events = evPage.items.filter(event=>event.seq<=res.seq && event.sim_time_ms<=res.sim_time_ms);
        }
        const sample: ReplayFrameSample = {
          run: res.state,
          events,
          timeMs: res.sim_time_ms,
          seq: res.seq,
        };
        if(desiredSeq!==undefined){
          pinnedSeqRef.current=res.seq;
          pinnedTimeRef.current=res.sim_time_ms;
          setPinnedSeq(res.seq);
        }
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
        if (controller.signal.aborted || reqId !== remoteRequestSeqRef.current) return;
        setLoadError(err instanceof Error ? err.message : '回放跳点加载失败');
      } finally {
        if (!controller.signal.aborted && reqId === remoteRequestSeqRef.current) {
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

  const canPreviewLocally = useCallback((timeMs: number): boolean => {
    if (!meta) return false;
    const store = storeRef.current;
    if (!store) return false;
    const clamped = clampReplayTimeMs(timeMs, meta.duration_ms);
    return store.hasCoverageForTime(clamped, fullyLoadedRef.current);
  }, [meta]);

  const seekToTime = useCallback((timeMs: number, options?: { scrubbing?: boolean }) => {
    if (!meta) return;
    const scrubbing = Boolean(options?.scrubbing);
    clearPinnedSeq();
    const clamped = clampReplayTimeMs(timeMs, meta.duration_ms);
    const store = storeRef.current;

    if (store && store.hasCoverageForTime(clamped, fullyLoadedRef.current)) {
      remoteRequestSeqRef.current += 1;
      remoteAbortRef.current?.abort();
      remoteSampleRef.current = null;
      setRemoteSample(null);
      setIsSeekingRemote(false);
      setIsScrubbing(scrubbing);
      const cursor = store.cursorAtTime(clamped);
      currentTimeRef.current = cursor.timeMs;
      currentSeqRef.current = cursor.seq;
      setCurrentTimeMs(cursor.timeMs);
      setCurrentSeq(cursor.seq);
      setTargetTimeMs(cursor.timeMs);
      setSeekVersion((v) => v + 1);
      return;
    }

    // Out of local loaded coverage (either still streaming or >20,000 events).
    setIsPlaying(false);
    setIsScrubbing(scrubbing);
    currentTimeRef.current = clamped;
    setCurrentTimeMs(clamped);
    setTargetTimeMs(clamped);
    if (!scrubbing) {
      fetchRemoteStateAt(clamped);
    }
  }, [clearPinnedSeq, fetchRemoteStateAt, meta]);

  const seekToEvent = useCallback((event: DomainEvent) => {
    if (!meta) return;
    setIsPlaying(false);
    setIsScrubbing(false);
    const store = storeRef.current;
    if (store && !store.exceedsClientBudget && event.seq <= store.loadedMaxSeq) {
      remoteRequestSeqRef.current += 1;
      remoteAbortRef.current?.abort();
      remoteSampleRef.current = null;
      setRemoteSample(null);
      setIsSeekingRemote(false);
      const projected = store.projectCanvasFrameAtSeq(event.seq, event.sim_time_ms);
      pinnedSeqRef.current = projected.seq;
      pinnedTimeRef.current = projected.timeMs;
      setPinnedSeq(projected.seq);
      currentTimeRef.current = projected.timeMs;
      currentSeqRef.current = projected.seq;
      setCurrentTimeMs(projected.timeMs);
      setCurrentSeq(projected.seq);
      setTargetTimeMs(projected.timeMs);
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
      if (event.code !== 'Space' || event.repeat || event.defaultPrevented ||
          document.querySelector('.replay-menu') || (event.target as Element)?.closest('[role=button],.ant-select,[role=slider]')) return;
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

  const effectiveAgentId = selectedAgentId;

  // Compute React-side projected run & visible events for side panels & timeline.
  const currentSample = useMemo<ReplayFrameSample | null>(() => {
    if (!enabled || !meta) return null;
    const store = storeRef.current;
    if (remoteSample && (remoteOnlyMode || !store?.hasCoverageForTime(currentTimeMs, fullyLoaded))) return remoteSample;
    if (store && store.hasCoverageForTime(currentTimeMs, fullyLoaded)) {
      const frame = isScrubbing
        ? (pinnedSeq !== null
            ? store.projectCanvasFrameAtSeq(pinnedSeq, currentTimeMs)
            : store.projectCanvasFrameAtTime(currentTimeMs))
        : (pinnedSeq !== null
            ? store.projectAtSeq(pinnedSeq, currentTimeMs)
            : store.projectAtTime(currentTimeMs));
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
  }, [currentSeq, currentTimeMs, enabled, fullyLoaded, isScrubbing, loadedEventsCount, meta, pinnedSeq, remoteOnlyMode, remoteSample]);

  const projectedSchedule = effectiveAgentId
    ? currentSample?.run?.replay_schedules?.[effectiveAgentId]
    : undefined;
  const shouldFetchAgentDetail = Boolean(
    enabled
    && meta
    && effectiveAgentId
    && !isSeekingRemote
    && !isScrubbing
    && !agentEndpointMissing
    && (agentDetailMode === 'memory'
      || (agentDetailMode === 'schedule' && projectedSchedule === undefined)),
  );

  // Debounce historical agent detail queries while paused so rapid seeks only send one final request.
  useEffect(() => {
    if (!shouldFetchAgentDetail || isPlaying || isScrubbing) return;
    const timer = window.setTimeout(() => {
      setAgentQuerySeq(currentSeq);
      setAgentQueryTimeMs(currentTimeMs);
    }, AGENT_DETAIL_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [currentSeq, currentTimeMs, isPlaying, isScrubbing, shouldFetchAgentDetail]);

  // Throttle historical agent-detail queries while playing so memories update smoothly
  // without flickering or flooding the backend.
  useEffect(() => {
    if (!shouldFetchAgentDetail || !isPlaying) return;
    let lastSyncedSeq = currentSeqRef.current;
    setAgentQuerySeq(lastSyncedSeq);
    setAgentQueryTimeMs(currentTimeRef.current);
    const timer = window.setInterval(() => {
      const nextSeq = currentSeqRef.current;
      if (nextSeq === lastSyncedSeq) return;
      lastSyncedSeq = nextSeq;
      setAgentQuerySeq(nextSeq);
      setAgentQueryTimeMs(currentTimeRef.current);
    }, 1_200);
    return () => window.clearInterval(timer);
  }, [isPlaying, shouldFetchAgentDetail]);

  const agentQuery = useQuery({
    queryKey: ['replay-agent', runId, effectiveAgentId, agentQuerySeq, agentQueryTimeMs],
    queryFn: ({ signal }) => getReplayAgent(runId, effectiveAgentId!, agentQuerySeq, agentQueryTimeMs, signal),
    enabled: shouldFetchAgentDetail,
    staleTime: 30_000,
    retry: false,
    // A backward seek must never retain a later agent memory while refetching.
    refetchOnWindowFocus: false,
  });

  useEffect(() => {
    if (!agentQuery.data || !effectiveAgentId) return;
    setRetainedAgentDetail({
      runId,
      agentId: effectiveAgentId,
      seq: agentQuerySeq,
      timeMs: agentQueryTimeMs,
      data: agentQuery.data,
    });
  }, [agentQuery.data, agentQuerySeq, agentQueryTimeMs, effectiveAgentId, runId]);

  useEffect(() => {
    if (agentQuery.error instanceof ApiError && agentQuery.error.status === 404) {
      setAgentEndpointMissing(true);
    }
  }, [agentQuery.error]);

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
    if(remoteSampleRef.current && (remoteOnlyMode || !store?.hasCoverageForTime(timeMs, fullyLoadedRef.current)))return remoteSampleRef.current;
    if (store && store.hasCoverageForTime(timeMs, fullyLoadedRef.current)) {
      const pinned = pinnedSeqRef.current;
      const frame = pinned !== null && Math.floor(timeMs) === Math.floor(pinnedTimeRef.current)
        ? store.projectCanvasFrameAtSeq(pinned, timeMs)
        : store.projectCanvasFrameAtTime(timeMs);
      return {
        run: frame.run,
        events: frame.visibleEvents,
        timeMs: frame.timeMs,
        seq: frame.seq,
      };
    }

    if (!meta) return null;
    return {
      run: meta.initial_state,
      events: [],
      timeMs: clampReplayTimeMs(timeMs, meta.duration_ms),
      seq: 0,
    };
  }, [meta, remoteOnlyMode]);

  const replayDrive = useMemo<ReplayDrive | undefined>(() => {
    if (!enabled || !meta) return undefined;
    return {
      playing: isPlaying && !remoteOnlyMode && !isSeekingRemote && !isScrubbing,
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
    isScrubbing,
    isSeekingRemote,
    meta,
    projectAt,
    remoteOnlyMode,
    seekVersion,
    speed,
    targetTimeMs,
  ]);

  const allLoadedEvents = useMemo<DomainEvent[]>(() => {
    if (!enabled || !meta) return [];
    const store = storeRef.current;
    if (store && store.loadedCount > 0) return store.allEvents();
    return remoteSample?.events ?? [];
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, loadedEventsCount, meta, remoteSample]);

  // Retain previous detail only when its cursor is <= current cursor (never leak future memories on backward seek).
  const safeRetainedDetail = !isSeekingRemote
    && retainedAgentDetail
    && retainedAgentDetail.runId === runId
    && retainedAgentDetail.agentId === effectiveAgentId
    && retainedAgentDetail.seq <= currentSeq
    && retainedAgentDetail.timeMs <= currentTimeMs
    ? retainedAgentDetail.data
    : undefined;
  const freshAgentDetail = !isSeekingRemote
    && agentQuerySeq <= currentSeq
    && agentQueryTimeMs <= currentTimeMs
    ? agentQuery.data
    : undefined;
  const selectedAgentDetail = freshAgentDetail ?? safeRetainedDetail;
  const selectedAgentSchedule = projectedSchedule ?? selectedAgentDetail?.schedule;
  const selectedAgentLoading = Boolean(
    shouldFetchAgentDetail && !selectedAgentDetail && agentQuery.isPending && !agentQuery.isError,
  );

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
    isScrubbing,
    replayDrive,
    selectedAgentDetail,
    selectedAgentSchedule,
    selectedAgentLoading,
    selectedAgentUnavailable: agentEndpointMissing,
    canPreviewLocally,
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
