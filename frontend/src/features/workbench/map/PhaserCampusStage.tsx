import { Alert, Button, Spin } from 'antd';
import { useEffect, useRef, useState } from 'react';
import type { MapPublicView } from '../../../api/maps';
import type { DomainEvent, RunState } from '../../../api/simulation';
import { createCampusPhaserScene } from './CampusPhaserScene';
import type { OverlayContentSnapshot, SceneBridge } from './CampusPhaserScene';
import { CampusMotionEngine } from './motion-engine';
import type { CameraCommand, ProjectedOverlayFrame, ReplayDrive } from './types';

interface PhaserCampusStageProps {
  run: RunState;
  mapInfo: MapPublicView | null;
  connected: boolean;
  selectedAgentId?: string;
  events: DomainEvent[];
  previewEvents: DomainEvent[];
  previewEmojiOverrides: Map<string, string>;
  previewActivityOverrides: Map<string, string>;
  followSelectedAgent: boolean;
  showLabels: boolean;
  showAllNameplates: boolean;
  cameraCommand: CameraCommand | null;
  replayDrive?: ReplayDrive;
  onWalk?: SceneBridge['onWalk'];
  onObjectTile?: SceneBridge['onObjectTile'];
  pickingObject?: boolean;
  onSelectAgent: (agentId: string) => void;
  onUserPanBreakFollow: () => void;
  onFrameProjected: (frame: ProjectedOverlayFrame) => void;
  onOverlayContentChange: (content: OverlayContentSnapshot) => void;
  onZoomChange: (zoom: number) => void;
}

/**
 * React 19 StrictMode-safe Phaser 3 canvas mount wrapper.
 * Phaser is dynamically imported into its own async chunk and never restarted on data polls.
 */
export function PhaserCampusStage({
  run,
  mapInfo,
  connected,
  selectedAgentId,
  events,
  previewEvents,
  previewEmojiOverrides,
  previewActivityOverrides,
  followSelectedAgent,
  showLabels,
  showAllNameplates,
  cameraCommand,
  replayDrive,
  onObjectTile,
  onWalk,
  pickingObject,
  onSelectAgent,
  onUserPanBreakFollow,
  onFrameProjected,
  onOverlayContentChange,
  onZoomChange,
}: PhaserCampusStageProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const motionEngineRef = useRef<CampusMotionEngine | null>(null);
  if (!motionEngineRef.current) {
    motionEngineRef.current = new CampusMotionEngine();
  }

  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [contextLost, setContextLost] = useState(false);
  const [remountSeq, setRemountSeq] = useState(0);

  const bridgeRef = useRef<SceneBridge | null>(null);
  if (!bridgeRef.current) {
    bridgeRef.current = {
      run,
      mapInfo,
      connected,
      selectedAgentId,
      events,
      previewEvents,
      previewEmojiOverrides,
      previewActivityOverrides,
      followSelectedAgent,
      showLabels,
      showAllNameplates,
      pendingCommand: cameraCommand,
      replayDrive,
      motionEngine: motionEngineRef.current,
      onSelectAgent,
      onUserPanBreakFollow,
      onFrameProjected,
      onOverlayContentChange,
      onZoomChange,
      onSceneReady: () => setReady(true),
      onSceneError: (message) => setError(message),
    };
  }

  // Push latest authoritative snapshot and UI toggles into the live bridge without remounting Phaser.
  const bridge = bridgeRef.current;
  bridge.run = run;
  bridge.mapInfo = mapInfo;
  bridge.connected = connected;
  bridge.selectedAgentId = selectedAgentId;
  bridge.events = events;
  bridge.previewEvents = previewEvents;
  bridge.previewEmojiOverrides = previewEmojiOverrides;
  bridge.previewActivityOverrides = previewActivityOverrides;
  bridge.followSelectedAgent = followSelectedAgent;
  bridge.showLabels = showLabels;
  bridge.showAllNameplates = showAllNameplates;
  bridge.pendingCommand = cameraCommand;
  bridge.replayDrive = replayDrive;
  bridge.onWalk = onWalk;
  bridge.onObjectTile = onObjectTile;
  bridge.pickingObject = pickingObject;
  bridge.onSelectAgent = onSelectAgent;
  bridge.onUserPanBreakFollow = onUserPanBreakFollow;
  bridge.onFrameProjected = onFrameProjected;
  bridge.onOverlayContentChange = onOverlayContentChange;
  bridge.onZoomChange = onZoomChange;

  useEffect(() => {
    bridgeRef.current?.motionEngine.setMap(mapInfo);
  }, [mapInfo]);

  useEffect(() => {
    bridgeRef.current?.motionEngine.syncSnapshot(run, connected, performance.now(), selectedAgentId);
  }, [run, connected, selectedAgentId]);

  const mapModeKey = mapInfo ? `grid:${mapInfo.map_id}:${mapInfo.version}:${run.run_id}` : 'legacy';

  useEffect(() => {
    const host = containerRef.current;
    if (!host) return;
    let disposed = false;
    let game: import('phaser').Game | null = null;
    let observer: ResizeObserver | null = null;
    let canvasEl: HTMLCanvasElement | null = null;

    const handleContextLost = (event: Event) => {
      event.preventDefault();
      if (!disposed) {
        setContextLost(true);
      }
    };
    const handleContextRestored = () => {
      if (!disposed) {
        setContextLost(false);
        setRemountSeq((seq) => seq + 1);
      }
    };

    setReady(false);
    setError(null);
    setContextLost(false);

    void import('phaser').then((mod) => {
      if (disposed || !host) return;
      const PhaserLib = (mod.default ?? mod) as typeof import('phaser');
      const liveBridge = bridgeRef.current!;
      liveBridge.motionEngine.syncSnapshot(
        liveBridge.run,
        liveBridge.connected,
        performance.now(),
        liveBridge.selectedAgentId,
      );

      const scene = createCampusPhaserScene(PhaserLib, liveBridge);
      const width = Math.max(320, Math.round(host.clientWidth));
      const height = Math.max(240, Math.round(host.clientHeight));

      game = new PhaserLib.Game({
        type: PhaserLib.AUTO,
        parent: host,
        width,
        height,
        backgroundColor: '#243f46',
        pixelArt: true,
        antialias: false,
        roundPixels: true,
        banner: false,
        audio: { noAudio: true },
        scale: {
          mode: PhaserLib.Scale.RESIZE,
          autoCenter: PhaserLib.Scale.NO_CENTER,
        },
        scene: [scene],
      });

      canvasEl = game.canvas;
      canvasEl?.addEventListener('webglcontextlost', handleContextLost, false);
      canvasEl?.addEventListener('webglcontextrestored', handleContextRestored, false);

      observer = new ResizeObserver((entries) => {
        if (disposed || !game?.scale.canvas) return;
        const rect = entries[0]?.contentRect;
        if (!rect) return;
        const w = Math.max(200, Math.round(rect.width));
        const h = Math.max(200, Math.round(rect.height));
        // RESIZE derives the canvas from parentSize, even when only the
        // focus panel changed and no window resize event was dispatched.
        game.scale.setParentSize(w, h);
      });
      observer.observe(host);
    }).catch((err: unknown) => {
      if (disposed) return;
      setError(err instanceof Error ? err.message : 'Phaser 3 引擎加载失败');
    });

    return () => {
      disposed = true;
      observer?.disconnect();
      canvasEl?.removeEventListener('webglcontextlost', handleContextLost, false);
      canvasEl?.removeEventListener('webglcontextrestored', handleContextRestored, false);
      if (game) {
        game.destroy(true);
        game = null;
      }
    };
  }, [mapModeKey, remountSeq]);

  return (
    <div className="phaser-canvas-host" ref={containerRef}>
      {!ready && !error && !contextLost && (
        <div className="phaser-loading-mask">
          <Spin description="正在加载校园像素引擎…" />
        </div>
      )}
      {contextLost && !error && (
        <div className="phaser-error-mask" data-testid="webgl-context-lost-mask">
          <Alert
            type="warning"
            showIcon
            title="地图图形上下文暂时中断"
            description="浏览器 GPU 上下文已重置，点击下方按钮即可恢复地图画布，当前回放进度不会丢失。"
            action={
              <Button size="small" type="primary" onClick={() => setRemountSeq((seq) => seq + 1)}>
                恢复地图画布
              </Button>
            }
          />
        </div>
      )}
      {error && (
        <div className="phaser-error-mask">
          <Alert
            type="error"
            showIcon
            title="地图渲染初始化失败"
            description={error}
            action={
              <Button size="small" type="primary" onClick={() => setRemountSeq((seq) => seq + 1)}>
                重新加载地图
              </Button>
            }
          />
        </div>
      )}
    </div>
  );
}
