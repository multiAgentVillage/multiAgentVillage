import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Card, Empty, Space, Spin, Tag } from 'antd';
import type { ReactNode } from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { getMap, type MapPublicView } from '../../api/maps';
import { activeSpots, groupsForMap } from './map/campus-layout';
import { PlayerPanel } from '../player/PlayerPanel';
import { usePlayer } from '../player/usePlayer';
import { useObjectPanel } from '../world-objects/useObjectPanel';
import { CampusDirectory } from './map/CampusDirectory';
import './map/campus-atlas.css';
import type { DomainEvent, RunState } from '../../api/simulation';
import { useUiStore } from '../../stores/ui-store';
import { buildPreviewDialogueEvents, isBubblePreviewAvailable } from './map/bubble-state';
import type { PreviewDialogueBundle } from './map/bubble-state';
import type { OverlayContentSnapshot } from './map/CampusPhaserScene';
import { MapOverlayLayer } from './map/MapOverlayLayer';
import type { MapOverlayHandle } from './map/MapOverlayLayer';
import { MapToolbar } from './map/MapToolbar';
import { PhaserCampusStage } from './map/PhaserCampusStage';
import { AppErrorBoundary } from '../../components/AppErrorBoundary';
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
  allowActions?: boolean;
  cleanView?: boolean;
  replayDrive?: ReplayDrive;
  onGroup?:(ids:string[])=>void; onSpeech?:(id:string)=>void;
  onFrameTime?: (ms: number) => void;
  destination?:{id:string}; onBlank?:()=>void;
  offline?: { map: MapPublicView; controls: ReactNode };
};

export function CampusMap({ run, events = emptyEvents, connected, selected, onSelect, replayDrive, offline, cleanView = false, allowActions = false, onFrameTime, destination, onBlank,onGroup,onSpeech }: MapProps) {
  const mapId = run.map_id ?? null;
  const mapQuery = useQuery({
    queryKey: ['map', mapId],
    queryFn: ({ signal }) => getMap(mapId!, signal),
    enabled: Boolean(mapId) && !offline,
    staleTime: Number.POSITIVE_INFINITY,
  });
  const info = offline?.map ?? mapQuery.data;
  const [open, setOpen] = useState(false);
  const atlas = Boolean(info && (offline || open));
  const spots = info ? activeSpots(info, run) : [];
  const groups = info ? groupsForMap(info, spots) : [];

  const followSelectedAgent = useUiStore((state) => state.followSelectedAgent);
  const setFollowSelectedAgent = useUiStore((state) => state.setFollowSelectedAgent);
  const toggleFollowSelectedAgent = useUiStore((state) => state.toggleFollowSelectedAgent);
  const showLabels = useUiStore((state) => state.showMapLabels);
  const toggleShowLabels = useUiStore((state) => state.toggleShowMapLabels);
  const showAllNameplates = useUiStore((state) => state.showAllNameplates);
  const toggleShowAllNameplates = useUiStore((state) => state.toggleShowAllNameplates);
  const selectAgent = useUiStore((state) => state.selectAgent);
  const focusRequestSeq = useUiStore((state) => state.focusRequestSeq);
  const handledFocus = useRef(focusRequestSeq);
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

  const lastClick=useRef({id:'',time:0});
  const commandSeqRef = useRef(0);
  const overlayRef = useRef<MapOverlayHandle | null>(null);
  const stageShellRef = useRef<HTMLDivElement | null>(null);
  const latestDisplayTimeRef = useRef(run.sim_time_ms);
  const [locationId, setLocationId] = useState<string>();

  useEffect(() => {
    if (!open) return;
    const prior = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const exit = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !expanded) setOpen(false);
    };
    window.addEventListener('keydown', exit);
    return () => {
      window.removeEventListener('keydown', exit);
      document.body.style.overflow = prior;
    };
  }, [open, expanded]);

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
    if (atlas || replayDrive || !previewAvailable || !previewEnabled) {
      setPreviewBundle(null);
      return;
    }
    setPreviewBundle(buildPreviewDialogueEvents(run, latestDisplayTimeRef.current));
    // Re-anchor only when preview is toggled on or run switches.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [atlas, Boolean(replayDrive), previewAvailable, previewEnabled, run.run_id]);

  const dispatchCameraCommand = useCallback((kind: CameraCommandKind) => {
    if (kind === 'reset') setFollowSelectedAgent(false);
    if (kind === 'reset' || kind === 'focus-selected') setLocationId(undefined);
    commandSeqRef.current += 1;
    setCameraCommand({ id: commandSeqRef.current, kind });
  }, [setFollowSelectedAgent]);

  function locate(kind: 'sector' | 'locate', value: string) {
    setFollowSelectedAgent(false);
    setLocationId(kind === 'locate' ? value : undefined);
    const id = ++commandSeqRef.current;
    setCameraCommand(kind === 'sector' ? { id, kind, sectorId: value } : { id, kind, locationId: value });
  }

  const player = usePlayer(run, connected, Boolean(!allowActions || replayDrive || offline));
  const playing = player.active && Boolean(info);
  const playerId = playing ? player.me?.agent_id : undefined;
  const { setWatching } = player;

  function follow(id: string) {
    if (id === playerId) selectAgent(id);
    else onSelect(id);
    setFollowSelectedAgent(true);
    dispatchCameraCommand('focus-selected');
  }

  useEffect(() => {
    if (handledFocus.current === focusRequestSeq) return;
    handledFocus.current = focusRequestSeq;
    // An explicit follow from the directory must aim the camera at the requested actor.
    if (playerId && selected && selected !== playerId) setWatching(true);
    dispatchCameraCommand('focus-selected');
  }, [dispatchCameraCommand, focusRequestSeq, playerId, selected, setWatching]);

  const handleToggleFollow = useCallback(() => {
    const next = !followSelectedAgent;
    if (next && playerId) selectAgent(playerId);
    toggleFollowSelectedAgent();
    if (next) {
      dispatchCameraCommand('focus-selected');
    }
  }, [dispatchCameraCommand, followSelectedAgent, playerId, selectAgent, toggleFollowSelectedAgent]);

  const handleUserPanBreakFollow = useCallback(() => {
    setFollowSelectedAgent(false);
  }, [setFollowSelectedAgent]);

  const handleFrameProjected = useCallback((frame: ProjectedOverlayFrame) => {
    overlayRef.current?.applyFrame(frame);
  }, []);

  const handleContainerMetrics = useCallback((simTimeMs: number, frozen: boolean, zoom: number) => {
    latestDisplayTimeRef.current = simTimeMs;
    onFrameTime?.(simTimeMs);
    const shell = stageShellRef.current;
    if (!shell) return;
    shell.dataset.simTimeMs = String(Math.floor(simTimeMs));
    shell.dataset.frozen = String(frozen);
    shell.dataset.zoom = zoom.toFixed(2);
  }, [onFrameTime]);

  const handleZoomChange = useCallback((zoom: number) => {
    setZoomPercent(Math.round(zoom * 100));
  }, []);

  useEffect(()=>{if(destination)locate('locate',destination.id)},[destination]);
  useEffect(() => {
    if (!playerId) return;
    selectAgent(playerId);
    setFollowSelectedAgent(true);
    dispatchCameraCommand('focus-selected');
  }, [playerId, run.run_id, selectAgent, setFollowSelectedAgent, dispatchCameraCommand]);
  const selectedId = playing ? player.me?.agent_id : selected;
  const selectedAgentName = run.agents.find((agent) => agent.agent_id === selectedId)?.name;
  function selectOnMap(id: string) {
    if (playing) {
      if (id === player.me?.agent_id) follow(id);
      else player.select(id);
    } else onSelect(id);
  }
  const enterPlayer = allowActions && player.me && !playing && info && !replayDrive && !offline
    ? <Button size="small" type="primary" onClick={() => {
        setWatching(false);
      }}>{player.me.chatting_with ? '有人找你 · 返回玩家' : '进入玩家模式'}</Button>
    : null;
  const hasBackgroundAgents = run.agents.length>0;
  const hasCoordinates = Boolean(mapId) || run.locations.some((location) => location.position);
  const frozen = replayDrive ? !replayDrive.playing : (run.status !== 'RUNNING' || !connected);

  const { controls: objects, picking, onObjectTile } = useObjectPanel(
    run, offline ? undefined : info, !playing && !cleanView && allowActions && !replayDrive && !offline && connected,
  );

  const interactions = !playing && (enterPlayer || objects)
    ? <Space size={6} wrap>{enterPlayer}{objects}</Space> : null;
  const extraBadges = atlas && info ? (
    <Space>{interactions}<span className="atlas-size">{info.width_tiles} × {info.height_tiles} 格</span></Space>
  ) : (
    <Space size={6} wrap>
      {info && !replayDrive && <Button size="small" onClick={() => setOpen(true)}>专注地图</Button>}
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

  const nav = info && <nav className="atlas-nav" aria-label="地图分区">
    <button onClick={() => dispatchCameraCommand('reset')}>全景</button>
    {groups.map(group => <button key={group.sector_id}
      onClick={() => locate('sector', group.sector_id)}>{group.name}</button>)}
  </nav>;
  const status = { DRAFT: '草稿', READY: '就绪', RUNNING: '运行中', PAUSED: '已暂停', FINISHED: '已结束', FAILED: '运行失败' };
  return <div className={atlas ? `campus-atlas${offline ? '' : ' atlas-modal'}` : 'campus-embedded'}>
    {atlas && <header className="atlas-header">
      <div className="atlas-brand">
        <svg width="38" height="38" viewBox="0 0 36 36" fill="none" aria-hidden shapeRendering="crispEdges">
          <path fill="#e8bd76" d="M4 29h28v3H4zM6 15h24v3H6zM8 13h4v-2h4V9h4v2h4v2h4v2H8zM17 3h2v7h-2z"/>
          <path fill="#97d8b9" d="M19 3h8v4h-8z"/><path fill="#f8efd3" d="M8 18h4v10H8zM16 18h4v10h-4zM24 18h4v10h-4z"/>
        </svg>
        <div>校园涌现<span>CAMPUS EMERGENCE</span></div>
      </div>
      {offline ? offline.controls : <div className="atlas-live">
        <span>{run.name}</span>
        <b>{connected ? status[run.status] : '连接中断 · 已冻结'}</b>
        <time>{Math.floor(run.sim_time_ms / 60000)}:{String(Math.floor(run.sim_time_ms / 1000) % 60).padStart(2, '0')}</time>
        <button onClick={() => { setExpanded(false); setOpen(false); }}>返回工作台</button>
      </div>}
    </header>}
    <div className={atlas ? `atlas-grid${expanded ? ' wide' : ''}` : undefined}>
    <Card title={atlas ? nav : '校园地图'} extra={extraBadges} className={`campus-map-card${expanded ? ' is-expanded' : ''}`}>
      {!hasCoordinates ? (
        <Empty description="这次运行没有地图坐标。" image={Empty.PRESENTED_IMAGE_SIMPLE} />
      ) : mapId && !info && mapQuery.isPending ? (
        <div className="campus-map-loading">
          <Spin description="正在读取地图元数据…" />
        </div>
      ) : mapId && !info && mapQuery.isError ? (
        <Alert
          type="error"
          showIcon
          title="无法加载格子地图元数据"
          description={mapQuery.error.message}
        />
      ) : (
        <>
          {!atlas && nav}
          <MapToolbar
            interactions={atlas ? null : interactions}
            zoomPercent={zoomPercent}
            selectedAgentName={selectedAgentName}
            followSelectedAgent={followSelectedAgent}
            showLabels={showLabels}
            showAllNameplates={showAllNameplates}
            hasBackgroundAgents={hasBackgroundAgents}
            expanded={expanded}
            previewAvailable={!atlas && !replayDrive && previewAvailable}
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
            onClick={e=>{if(!playing && !picking && e.target instanceof HTMLCanvasElement&&e.detail===1&&e.target.dataset.hit!=='yes')onBlank?.()}}
            className={`campus-stage-shell${expanded ? ' is-expanded' : ''}`}
            data-testid="campus-map"
            data-map-mode={mapId ? 'grid' : 'legacy'}
            data-sim-time-ms={Math.floor(run.sim_time_ms)}
            data-frozen={String(frozen)}
            data-zoom={(zoomPercent / 100).toFixed(2)}
          >
            <AppErrorBoundary scope="stage">
              <PhaserCampusStage
                run={run}
                mapInfo={info ?? null}
                connected={connected}
                selectedAgentId={selectedId}
                events={events}
                previewEvents={previewBundle?.events ?? emptyEvents}
                previewEmojiOverrides={previewBundle?.emojiOverrides ?? emptyStringMap}
                previewActivityOverrides={previewBundle?.activityOverrides ?? emptyStringMap}
                followSelectedAgent={followSelectedAgent}
                showLabels={showLabels}
                showAllNameplates={showAllNameplates}
                cameraCommand={cameraCommand}
                replayDrive={replayDrive}
                pickingObject={picking}
                onWalk={!cleanView && playing && player.enabled ? player.walk : undefined}
                onObjectTile={playing || cleanView ? undefined : onObjectTile}
                onSelectAgent={id=>{
                  if (cleanView && playing) return;
                  if (playing) return selectOnMap(id);
                  const now=performance.now();
                  if(lastClick.current.id===id&&now-lastClick.current.time<400)follow(id);
                  else onSelect(id);
                  lastClick.current={id,time:now};
                }}
                onUserPanBreakFollow={handleUserPanBreakFollow}
                onFrameProjected={handleFrameProjected}
                onOverlayContentChange={setOverlayContent}
                onZoomChange={handleZoomChange}
              />
            </AppErrorBoundary>
            <MapOverlayLayer
              ref={overlayRef}
              content={overlayContent}
              onSelectAgent={selectOnMap}
              onFollow={playing ? selectOnMap : follow} onSpeech={onSpeech} onGroup={onGroup}
              onContainerMetrics={handleContainerMetrics}
            />
            {playing && player.me && <PlayerPanel key={run.run_id} run={run} events={events}
              controls={player} focus={() => follow(player.me!.agent_id)} />}
          </div>
        </>
      )}
    </Card>
    {atlas && info && <CampusDirectory run={run} spots={spots} map={info} selected={selectedId}
      onAgent={playing ? selectOnMap : follow} onLocation={value => locate('locate', value)} locationId={locationId} />}
    </div>
  </div>;
}
