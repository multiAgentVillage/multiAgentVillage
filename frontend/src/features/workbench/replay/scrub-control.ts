export const SCRUB_LOCAL_THROTTLE_MS = 100;
export const AGENT_DETAIL_DEBOUNCE_MS = 150;
export const LIGHTING_REFRESH_MIN_INTERVAL_MS = 120;

export function clampReplayTimeMs(raw: number, durationMs: number): number {
  const maxMs = Number.isFinite(durationMs) && durationMs > 0 ? Math.floor(durationMs) : 0;
  if (!Number.isFinite(raw) || raw <= 0) return 0;
  return Math.min(Math.floor(raw), maxMs);
}

export interface LightingRefreshCheck {
  signature: string;
  previousSignature: string;
  nowMs: number;
  lastRefreshNowMs: number;
  minIntervalMs?: number;
}

export function shouldRefreshLighting({
  signature,
  previousSignature,
  nowMs,
  lastRefreshNowMs,
  minIntervalMs = LIGHTING_REFRESH_MIN_INTERVAL_MS,
}: LightingRefreshCheck): boolean {
  if (signature === previousSignature) return false;
  if (!previousSignature || !Number.isFinite(lastRefreshNowMs)) return true;
  return nowMs - lastRefreshNowMs >= minIntervalMs;
}

export interface ScrubSchedulerOptions {
  throttleMs?: number;
  now?: () => number;
  setTimer?: (fn: () => void, delayMs: number) => ReturnType<typeof setTimeout>;
  clearTimer?: (handle: ReturnType<typeof setTimeout>) => void;
  canPreviewLocally: (timeMs: number) => boolean;
  onPreview: (timeMs: number) => void;
  onCommit: (timeMs: number) => void;
}

export interface ScrubScheduler {
  scrub: (timeMs: number) => void;
  commit: (timeMs: number) => void;
  cancel: () => void;
  isScrubbing: () => boolean;
}

/**
 * Decouples high-frequency slider pointer moves from expensive timeline projection
 * and remote seek fetches. Local covered seeks are throttled; uncovered/remote seeks
 * wait until pointer release (`commit`) so rapid dragging never storms the backend.
 */
export function createScrubScheduler(options: ScrubSchedulerOptions): ScrubScheduler {
  const throttleMs = Math.max(0, options.throttleMs ?? SCRUB_LOCAL_THROTTLE_MS);
  const now = options.now ?? (() => (typeof performance !== 'undefined' ? performance.now() : Date.now()));
  const setTimer = options.setTimer ?? ((fn, ms) => globalThis.setTimeout(fn, ms));
  const clearTimer = options.clearTimer ?? ((handle) => globalThis.clearTimeout(handle));

  let active = false;
  let lastPreviewAt = Number.NEGATIVE_INFINITY;
  let pendingTimeMs: number | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;

  const clearPendingTimer = () => {
    if (timer !== null) {
      clearTimer(timer);
      timer = null;
    }
  };

  const flushPreview = () => {
    timer = null;
    if (!active || pendingTimeMs === null) return;
    const target = pendingTimeMs;
    pendingTimeMs = null;
    if (!options.canPreviewLocally(target)) return;
    lastPreviewAt = now();
    options.onPreview(target);
  };

  return {
    scrub(timeMs: number) {
      active = true;
      if (!options.canPreviewLocally(timeMs)) {
        pendingTimeMs = null;
        clearPendingTimer();
        return;
      }
      const currentNow = now();
      const elapsed = currentNow - lastPreviewAt;
      if (elapsed >= throttleMs) {
        clearPendingTimer();
        pendingTimeMs = null;
        lastPreviewAt = currentNow;
        options.onPreview(timeMs);
        return;
      }
      pendingTimeMs = timeMs;
      if (timer === null) {
        timer = setTimer(flushPreview, Math.max(0, throttleMs - elapsed));
      }
    },

    commit(timeMs: number) {
      active = false;
      pendingTimeMs = null;
      clearPendingTimer();
      lastPreviewAt = now();
      options.onCommit(timeMs);
    },

    cancel() {
      active = false;
      pendingTimeMs = null;
      clearPendingTimer();
    },

    isScrubbing() {
      return active;
    },
  };
}
