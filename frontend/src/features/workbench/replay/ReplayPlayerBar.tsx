import { useEffect, useMemo, useRef, useState } from 'react';
import { buildReplayShareUrl, copyTextToClipboard } from '../../../api/access-mode';
import { campusStamp } from '../campus-time';
import { Alert, Button, Segmented, Slider, Space, Tag, Typography } from 'antd';
import { simTime } from '../Workbench';
import { createScrubScheduler } from './scrub-control';
import type { ScrubScheduler } from './scrub-control';
import { REPLAY_SPEEDS } from './useReplayController';
import type { ReplayControllerState, ReplaySpeed } from './useReplayController';

export function ReplayPlayerBar({ controller }: { controller: ReplayControllerState }) {
  const {
    meta,
    isPlaying,
    speed,
    currentTimeMs,
    currentSeq,
    durationMs,
    totalSeq,
    loadedEventsCount,
    fullyLoaded,
    loadError,
    remoteOnlyMode,
    isSeekingRemote,
    canPreviewLocally,
    togglePlay,
    setSpeed,
    seekToTime,
    stepBy,
    restart,
  } = controller;

  const [draftTimeMs, setDraftTimeMs] = useState<number | null>(null);
  const [copiedLink, setCopiedLink] = useState(false);
  const draftTimeRef = useRef<number | null>(null);
  draftTimeRef.current = draftTimeMs;

  const callbacksRef = useRef({ canPreviewLocally, seekToTime });
  callbacksRef.current = { canPreviewLocally, seekToTime };

  const commitDraftIfActive = () => {
    const pending = draftTimeRef.current;
    if (pending === null) return;
    draftTimeRef.current = null;
    setDraftTimeMs(null);
    schedulerRef.current?.commit(pending);
  };

  const schedulerRef = useRef<ScrubScheduler | null>(null);
  if (!schedulerRef.current) {
    schedulerRef.current = createScrubScheduler({
      canPreviewLocally: (ms) => callbacksRef.current.canPreviewLocally(ms),
      onPreview: (ms) => callbacksRef.current.seekToTime(ms, { scrubbing: true }),
      onCommit: (ms) => callbacksRef.current.seekToTime(ms, { scrubbing: false }),
    });
  }

  useEffect(() => {
    setDraftTimeMs(null);
    schedulerRef.current?.cancel();
    return () => {
      schedulerRef.current?.cancel();
    };
  }, [meta?.run_id]);

  const clock = meta?.initial_state.campus_clock;
  const time = (ms: number) => {
    const safeMs = Number.isFinite(ms) ? Math.max(0, ms) : 0;
    return clock ? campusStamp(clock, safeMs) : simTime(safeMs);
  };
  const marks = useMemo(() => {
    const points = new Map<number, (typeof controller.allLoadedEvents)[number]>();
    for (const event of controller.allLoadedEvents) {
      if (
        !['ActivityTimeChanged', 'NoticePublished', 'RunPaused', 'RunResumed', 'RunStopped'].includes(event.type)
        && !(event.type === 'ActionStarted' && event.payload.activity_id)
      ) continue;
      const bucket = Math.floor((160 * event.sim_time_ms) / Math.max(durationMs, 1));
      if (!points.has(bucket)) points.set(bucket, event);
    }
    return [...points.values()];
  }, [controller.allLoadedEvents, durationMs]);
  const sliderMax = Math.max(1, durationMs);
  const canPlay = Boolean(meta) && !remoteOnlyMode && durationMs > 0;
  const shownTimeMs = draftTimeMs ?? currentTimeMs;

  const handleCopyShareLink = () => {
    if (!meta) return;
    const url = buildReplayShareUrl(window.location.origin, window.location.pathname, meta.run_id);
    void copyTextToClipboard(url).then((ok) => {
      if (ok) {
        setCopiedLink(true);
        window.setTimeout(() => setCopiedLink(false), 2000);
      }
    });
  };

  return (
    <div className="replay-player-bar" data-testid="replay-player-bar">
      {meta?.is_live_running && (
        <Alert
          type="info"
          showIcon
          className="replay-banner"
          data-testid="replay-running-notice"
          title={`当前运行仍在后台推进；本回放仅展示截至进入时刻已提交的历史（至 ${simTime(durationMs)} / #${totalSeq}），可随时切回实时监控。`}
        />
      )}
      {remoteOnlyMode && (
        <Alert
          type="info"
          showIcon
          className="replay-banner"
          title={`本次运行事件量超过前端内存预算（#${totalSeq} 条），已切换为后端权威按需寻址模式：请拖动进度条松手后跳转，或点击事件时间线定位。`}
        />
      )}
      {loadError && (
        <Alert
          type="warning"
          showIcon
          className="replay-banner"
          title="历史事件拉取遇到异常"
          description={loadError}
        />
      )}

      <div className="replay-controls-row">
        <Space size={8} wrap>
          <Button
            type="primary"
            data-testid="replay-toggle-play"
            disabled={!canPlay}
            onClick={togglePlay}
          >
            {isPlaying ? '暂停' : '播放'}
          </Button>
          <Button
            data-testid="replay-restart"
            disabled={!meta}
            onClick={() => {
              setDraftTimeMs(null);
              schedulerRef.current?.cancel();
              restart();
            }}
          >
            重播
          </Button>
          <Button
            size="small"
            data-testid="replay-step-back"
            disabled={!meta || durationMs === 0}
            onClick={() => {
              setDraftTimeMs(null);
              schedulerRef.current?.cancel();
              stepBy(-5_000);
            }}
          >
            -5s
          </Button>
          <Button
            size="small"
            data-testid="replay-step-forward"
            disabled={!meta || durationMs === 0}
            onClick={() => {
              setDraftTimeMs(null);
              schedulerRef.current?.cancel();
              stepBy(5_000);
            }}
          >
            +5s
          </Button>
          <Segmented<ReplaySpeed>
            size="small"
            data-testid="replay-speed-selector"
            value={speed}
            disabled={!canPlay}
            onChange={(value) => setSpeed(value)}
            options={REPLAY_SPEEDS.map((value) => ({ value, label: `${value}x` }))}
          />
          <Button
            size="small"
            data-testid="replay-copy-link"
            disabled={!meta}
            onClick={handleCopyShareLink}
          >
            {copiedLink ? '已复制链接' : '复制回放链接'}
          </Button>
        </Space>

        <Space size={6} wrap className="replay-status">
          <Tag color="green" data-testid="replay-zero-llm-badge">只读回放</Tag>
          {remoteOnlyMode ? (
            <Tag color="blue">{isSeekingRemote ? '后端寻址中…' : '按需后端寻址'}</Tag>
          ) : fullyLoaded ? (
            <Tag color="green" data-testid="replay-load-status">已就绪 · {loadedEventsCount} 条事件</Tag>
          ) : (
            <Tag color="processing" data-testid="replay-load-status">
              加载事件 {loadedEventsCount}/{totalSeq}
            </Tag>
          )}
          <Typography.Text type="secondary" className="replay-shortcut-hint">
            空格键播放/暂停
          </Typography.Text>
        </Space>
      </div>

      <div className="replay-scrubber-row">
        <Typography.Text strong className="replay-time-label" data-testid="replay-current-time">
          {time(shownTimeMs).split(' ').at(-1)}
        </Typography.Text>
        <div
          className="replay-slider-wrap"
          data-testid="replay-scrubber"
          style={{ position: 'relative' }}
          onKeyUp={(event) => {
            if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown'].includes(event.key)) {
              commitDraftIfActive();
            }
          }}
          onBlur={() => commitDraftIfActive()}
        >
          {marks.map((e) => (
            <button
              key={e.seq}
              className="time-pin"
              aria-label={time(e.sim_time_ms) + e.type}
              title={time(e.sim_time_ms) + ' · ' + e.type}
              style={{ left: `${(100 * e.sim_time_ms) / sliderMax}%` }}
              onClick={() => {
                setDraftTimeMs(null);
                schedulerRef.current?.cancel();
                controller.seekToEvent(e);
              }}
            />
          ))}
          <Slider
            min={0}
            max={sliderMax}
            value={Math.min(shownTimeMs, sliderMax)}
            disabled={!meta || durationMs === 0}
            tooltip={{ formatter: (val) => (typeof val === 'number' && Number.isFinite(val) ? time(val) : '00:00') }}
            onChange={(value) => {
              if (typeof value === 'number' && Number.isFinite(value)) {
                setDraftTimeMs(value);
                schedulerRef.current?.scrub(value);
              }
            }}
            onChangeComplete={(value) => {
              setDraftTimeMs(null);
              if (typeof value === 'number' && Number.isFinite(value)) {
                schedulerRef.current?.commit(value);
              } else {
                schedulerRef.current?.cancel();
              }
            }}
          />
        </div>
        <Typography.Text type="secondary" className="replay-time-label" data-testid="replay-duration">
          {time(durationMs).split(' ').at(-1)}
        </Typography.Text>
        <Typography.Text type="secondary" className="replay-seq-label" data-testid="replay-seq-readout">
          #{currentSeq} / #{totalSeq}
        </Typography.Text>
      </div>
    </div>
  );
}
