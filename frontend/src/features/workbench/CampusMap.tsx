import { useQuery } from '@tanstack/react-query';
import { Alert, Card, Empty, Space, Spin, Tag } from 'antd';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { getMap } from '../../api/maps';
import type { DomainEvent, RunState } from '../../api/simulation';
import { useUiStore } from '../../stores/ui-store';
import { buildPreviewDialogueEvents, isBubblePreviewAvailable } from './map/bubble-state';
import type { PreviewDialogueBundle } from './map/bubble-state';
import type { OverlayContentSnapshot } from './map/CampusPhaserScene';
import { MapOverlayLayer } from './map/MapOverlayLayer';
import type { MapOverlayHandle } from './map/MapOverlayLayer';
import { MapToolbar } from './map/MapToolbar';
import { PhaserCampusStage } from './map/PhaserCampusStage';
import type { CameraCommand, CameraCommandKind, ProjectedOverlayFrame, ReplayDrive } from './map/types';

const emptyEvents: DomainEvent[] = [];
const emptyStringMap = new Map<string, string>();
const initialOverlayContent: OverlayContentSnapshot = { agents: [], bubbles: [], labels: [] };

type MapProps = {
  run: RunState;
  events?: DomainEvent[];
  connected: boolean;
  selected?: string;
  onSelect: (id: string) => void;
  replayDrive?: ReplayDrive;
};

export function CampusMap({ run, events = emptyEvents, connected, selected, onSelect, replayDrive }: MapProps) {
  const mapId = run.map_id ?? null;
  const mapQuery = useQuery({
    queryKey: ['map', mapId],
    queryFn: ({ signal }) => getMap(mapId!, signal),
    enabled: Boolean(mapId),
    staleTime: Number.POSITIVE_INFINITY,
  });

  const followSelectedAgent = useUiStore((state) => state.followSelectedAgent);
  const setFollowSelectedAgent = useUiStore((state) => state.setFollowSelectedAgent);
  const toggleFollowSelectedAgent = useUiStore((state) => state.toggleFollowSelectedAgent);
  const showLabels = useUiStore((state) => state.showMapLabels);
  const toggleShowLabels = useUiStore((state) => state.toggleShowMapLabels);
  const showAllNameplates = useUiStore((state) => state.showAllNameplates);
  const toggleShowAllNameplates = useUiStore((state) => state.toggleShowAllNameplates);
  const focusRequestSeq = useUiStore((state) => state.focusRequestSeq);
  const expanded = useUiStore((state) => state.mapExpanded);
  const setExpanded = useUiStore((state) => state.setMapExpanded);
  const toggleExpanded = useUiStore((state) => state.toggleMapExpanded);
  const previewEnabled = useUiStore((state) => state.previewBubblesEnabled);
  const togglePreview = useUiStore((state) => state.togglePreviewBubbles);

  const previewAvailable = useMemo(
    () => isBubblePreviewAvailable(import.meta.env.DEV, typeof window !== 'undefined' ? window.location.search : ''),
    [],
  );

  const [zoomPercent, setZoomPercent] = useState(100);
  const [cameraCommand, setCameraCommand] = useState<CameraCommand | null>(null);
  const [overlayContent, setOverlayContent] = useState<OverlayContentSnapshot>(initialOverlayContent);
  const [previewBundle, setPreviewBundle] = useState<PreviewDialogueBundle | null>(null);

  const commandSeqRef = useRef(0);
  const overlayRef = useRef<MapOverlayHandle | null>(null);
  const stageShellRef = useRef<HTMLDivElement | null>(null);
  const latestDisplayTimeRef = useRef(run.sim_time_ms);

  // Sync Escape key to exit expanded viewport gracefully.
  useEffect(() => {
    if (!expanded) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setExpanded(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [expanded, setExpanded]);

  // Anchor read-only preview bubbles to the current display time when toggled on.
  useEffect(() => {
    if (!previewAvailable || !previewEnabled) {
      setPreviewBundle(null);
      return;
    }
    setPreviewBundle(buildPreviewDialogueEvents(run, latestDisplayTimeRef.current));
    // Re-anchor only when preview is toggled on or run switches.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [previewAvailable, previewEnabled, run.run_id]);

  const dispatchCameraCommand = useCallback((kind: CameraCommandKind) => {
    commandSeqRef.current += 1;
    setCameraCommand({ id: commandSeqRef.current, kind });
  }, []);

  useEffect(() => {
    if (focusRequestSeq > 0) {
      dispatchCameraCommand('focus-selected');
    }
  }, [dispatchCameraCommand, focusRequestSeq]);

  const handleToggleFollow = useCallback(() => {
    const next = !followSelectedAgent;
    toggleFollowSelectedAgent();
    if (next) {
      dispatchCameraCommand('focus-selected');
    }
  }, [dispatchCameraCommand, followSelectedAgent, toggleFollowSelectedAgent]);

  const handleUserPanBreakFollow = useCallback(() => {
    setFollowSelectedAgent(false);
  }, [setFollowSelectedAgent]);

  const handleFrameProjected = useCallback((frame: ProjectedOverlayFrame) => {
    overlayRef.current?.applyFrame(frame);
  }, []);

  const handleContainerMetrics = useCallback((simTimeMs: number, frozen: boolean, zoom: number) => {
    latestDisplayTimeRef.current = simTimeMs;
    const shell = stageShellRef.current;
    if (!shell) return;
    shell.dataset.simTimeMs = String(Math.floor(simTimeMs));
    shell.dataset.frozen = String(frozen);
    shell.dataset.zoom = zoom.toFixed(2);
  }, []);

  const handleZoomChange = useCallback((zoom: number) => {
    setZoomPercent(Math.round(zoom * 100));
  }, []);

  const selectedAgentName = run.agents.find((agent) => agent.agent_id === selected)?.name;
  const hasBackgroundAgents = run.agents.some((agent) => agent.tier === 'background');
  const hasCoordinates = Boolean(mapId) || run.locations.some((location) => location.position);
  const frozen = replayDrive ? !replayDrive.playing : (run.status !== 'RUNNING' || !connected);

  const extraBadges = (
    <Space size={6} wrap>
      {replayDrive && <Tag color="purple">零 LLM 回放</Tag>}
      {mapId ? (
        <Tag color="cyan">Phaser 3 · {mapId}</Tag>
      ) : (
        <Tag>Phaser 3 · 兼容视图</Tag>
      )}
      {frozen && (
        <Tag color={replayDrive ? 'gold' : (connected ? 'gold' : 'red')}>
          {replayDrive ? '回放已暂停' : (connected ? '画面已冻结' : '离线冻结')}
        </Tag>
      )}
    </Space>
  );

  return (
    <Card title="校园地图" extra={extraBadges} className={`campus-map-card${expanded ? ' is-expanded' : ''}`}>
      {!hasCoordinates ? (
        <Empty description="这次运行没有地图坐标。" image={Empty.PRESENTED_IMAGE_SIMPLE} />
      ) : mapId && mapQuery.isPending ? (
        <div className="campus-map-loading">
          <Spin description="正在读取地图元数据…" />
        </div>
      ) : mapId && mapQuery.isError ? (
        <Alert
          type="error"
          showIcon
          title="无法加载格子地图元数据"
          description={mapQuery.error.message}
        />
      ) : (
        <>
          <MapToolbar
            zoomPercent={zoomPercent}
            selectedAgentName={selectedAgentName}
            followSelectedAgent={followSelectedAgent}
            showLabels={showLabels}
            showAllNameplates={showAllNameplates}
            hasBackgroundAgents={hasBackgroundAgents}
            expanded={expanded}
            previewAvailable={!replayDrive && previewAvailable}
            previewEnabled={!replayDrive && previewEnabled}
            onCameraCommand={dispatchCameraCommand}
            onToggleFollow={handleToggleFollow}
            onToggleLabels={toggleShowLabels}
            onToggleAllNameplates={toggleShowAllNameplates}
            onToggleExpand={toggleExpanded}
            onTogglePreview={togglePreview}
          />
          <div
            ref={stageShellRef}
            className={`campus-stage-shell${expanded ? ' is-expanded' : ''}`}
            data-testid="campus-map"
            data-map-mode={mapId ? 'grid' : 'legacy'}
            data-sim-time-ms={Math.floor(run.sim_time_ms)}
            data-frozen={String(frozen)}
            data-zoom={(zoomPercent / 100).toFixed(2)}
          >
            <PhaserCampusStage
              run={run}
              mapInfo={mapQuery.data ?? null}
              connected={connected}
              selectedAgentId={selected}
              events={events}
              previewEvents={previewBundle?.events ?? emptyEvents}
              previewEmojiOverrides={previewBundle?.emojiOverrides ?? emptyStringMap}
              previewActivityOverrides={previewBundle?.activityOverrides ?? emptyStringMap}
              followSelectedAgent={followSelectedAgent}
              showLabels={showLabels}
              showAllNameplates={showAllNameplates}
              cameraCommand={cameraCommand}
              replayDrive={replayDrive}
              onSelectAgent={onSelect}
              onUserPanBreakFollow={handleUserPanBreakFollow}
              onFrameProjected={handleFrameProjected}
              onOverlayContentChange={setOverlayContent}
              onZoomChange={handleZoomChange}
            />
            <MapOverlayLayer
              ref={overlayRef}
              content={overlayContent}
              onSelectAgent={onSelect}
              onContainerMetrics={handleContainerMetrics}
            />
          </div>
        </>
      )}
    </Card>
  );
}
