import type Phaser from 'phaser';
import type { MapPublicView } from '../../../api/maps.ts';
import type { DomainEvent, RunState } from '../../../api/simulation.ts';
import {
  normalizeTiledMapData,
  resolveMapAssetSpec,
  resolveSpriteSheetSpec,
  SPRITE_SHEET_REGISTRY,
  spriteIdleFrame,
  spriteWalkFrames,
} from './asset-registry.ts';
import type { TiledMapData } from './asset-registry.ts';
import { estimateBubbleBox, resolveBubbleLayout } from './bubble-layout.ts';
import {
  extractSpeechBubbles,
  indexDialogueEvents,
  MAX_CONCURRENT_BUBBLES,
} from './bubble-state.ts';
import type { CampusMotionEngine } from './motion-engine.ts';
import {
  COMPACT_ZOOM_THRESHOLD,
  estimateArenaLabelBox,
  estimateNameplateBox,
  resolveNameplateLayout,
} from './nameplate-layout.ts';
import type { NameplateRect } from './nameplate-layout.ts';
import { buildOverlayContentSignature } from './overlay-helpers.ts';
import type {
  CameraCommand,
  FacingDirection,
  MapLabelModel,
  ProjectedAgentOverlay,
  ProjectedBubbleOverlay,
  ProjectedLabelOverlay,
  ProjectedOverlayFrame,
  ReplayDrive,
  ResolvedAgentPose,
  SpeechBubbleModel,
} from './types.ts';

export interface OverlayContentSnapshot {
  agents: Array<{
    agentId: string;
    name: string;
    emoji: string | null;
    activityDescription: string | null;
    selected: boolean;
    spriteKey: string;
    tier: 'core' | 'background';
  }>;
  bubbles: SpeechBubbleModel[];
  labels: MapLabelModel[];
}

export interface SceneBridge {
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
  pendingCommand: CameraCommand | null;
  replayDrive?: ReplayDrive;
  motionEngine: CampusMotionEngine;
  onSelectAgent: (agentId: string) => void;
  onUserPanBreakFollow: () => void;
  onFrameProjected: (frame: ProjectedOverlayFrame) => void;
  onOverlayContentChange: (content: OverlayContentSnapshot) => void;
  onZoomChange: (zoom: number) => void;
  onSceneReady: () => void;
  onSceneError: (message: string) => void;
}

const LEGACY_WIDTH = 800;
const LEGACY_HEIGHT = 500;
const DRAG_THRESHOLD_PX = 5;
const MAX_ZOOM = 2.4;
const FOLLOW_LERP = 0.16;

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

function buildMapLabels(run: RunState, mapInfo: MapPublicView | null): MapLabelModel[] {
  const notesByLocation = new Map(
    run.locations.map((loc) => [loc.location_id, { count: loc.notes?.length ?? 0, isOpen: loc.is_open }]),
  );

  if (!mapInfo) {
    return run.locations
      .filter((loc): loc is typeof loc & { position: NonNullable<typeof loc.position> } => Boolean(loc.position))
      .map((loc) => ({
        id: `legacy:${loc.location_id}`,
        text: loc.name,
        worldX: loc.position.x,
        worldY: loc.position.y - 16,
        kind: 'legacy',
        noteCount: loc.notes?.length ?? 0,
        isOpen: loc.is_open,
      }));
  }

  // Group spots by arena to compute clean arena label centroids.
  const arenaSpots = new Map<string, Array<{ x: number; y: number }>>();
  for (const spot of mapInfo.spots) {
    const list = arenaSpots.get(spot.arena_id) ?? [];
    list.push(spot.position);
    arenaSpots.set(spot.arena_id, list);
  }

  const labels: MapLabelModel[] = [];
  for (const arena of mapInfo.arenas) {
    const pts = arenaSpots.get(arena.arena_id);
    if (!pts || pts.length === 0) continue;
    const avgX = pts.reduce((sum, p) => sum + p.x, 0) / pts.length;
    const minY = Math.min(...pts.map((p) => p.y));
    labels.push({
      id: `arena:${arena.arena_id}`,
      text: arena.name,
      worldX: avgX,
      worldY: Math.max(24, minY - 46),
      kind: 'arena',
      noteCount: 0,
      isOpen: true,
    });
  }

  for (const spot of mapInfo.spots) {
    const meta = notesByLocation.get(spot.location_id);
    labels.push({
      id: `spot:${spot.location_id}`,
      text: spot.object_name || spot.name,
      worldX: spot.position.x,
      worldY: spot.position.y + 18,
      kind: 'spot',
      noteCount: meta?.count ?? 0,
      isOpen: meta?.isOpen ?? true,
    });
  }
  return labels;
}

export function createCampusPhaserScene(
  PhaserLib: typeof Phaser,
  bridge: SceneBridge,
): Phaser.Scene {
  class CampusPhaserScene extends PhaserLib.Scene {
    private worldWidth = LEGACY_WIDTH;
    private worldHeight = LEGACY_HEIGHT;
    private minZoom = 0.35;
    private fitZoom = 1;
    private sprites = new Map<string, Phaser.GameObjects.Sprite>();
    private selectionRing: Phaser.GameObjects.Graphics | null = null;
    private legacyGraphics: Phaser.GameObjects.Graphics | null = null;
    private legacyRouteSignature = '';
    private lastCommandId = -1;
    private lastContentSignature = '';
    private lastZoomPercent = -1;
    private labelsCache: MapLabelModel[] = [];
    private lastLabelRunSignature = '';
    private lastEventsRef: DomainEvent[] | null = null;
    private indexedDialogueEvents: DomainEvent[] = [];
    private isDragging = false;
    private didDrag = false;
    private dragStartX = 0;
    private dragStartY = 0;
    private dragStartScrollX = 0;
    private dragStartScrollY = 0;
    private initialized = false;

    constructor() {
      super({ key: 'CampusPhaserScene' });
    }

    preload(): void {
      const mapInfo = bridge.mapInfo;
      if (mapInfo) {
        const asset = resolveMapAssetSpec(mapInfo.map_id);
        this.worldWidth = mapInfo.width_tiles * mapInfo.tile_size_px;
        this.worldHeight = mapInfo.height_tiles * mapInfo.tile_size_px;
        this.load.image(`tiles:${mapInfo.map_id}`, asset.tilesetImageUrl);
        this.load.json(`tiled-raw:${mapInfo.map_id}`, mapInfo.tiled_map_url);
      } else {
        this.worldWidth = LEGACY_WIDTH;
        this.worldHeight = LEGACY_HEIGHT;
      }

      for (const spec of Object.values(SPRITE_SHEET_REGISTRY)) {
        this.load.spritesheet(spec.key, spec.url, {
          frameWidth: spec.frameWidth,
          frameHeight: spec.frameHeight,
        });
      }

      this.load.on('loaderror', (file: { key?: string; src?: string }) => {
        bridge.onSceneError(`素材加载失败：${file.src ?? file.key ?? '未知资源'}`);
      });
    }

    create(): void {
      this.registerWalkAnimations();

      if (bridge.mapInfo) {
        this.buildTiledWorld(bridge.mapInfo);
      } else {
        this.buildLegacyWorld();
      }

      this.selectionRing = this.add.graphics();
      this.selectionRing.setDepth(95);

      this.setupCameraAndInput();
      this.scale.on('resize', this.handleResize, this);

      this.events.once('shutdown', this.cleanupScene, this);
      this.events.once('destroy', this.cleanupScene, this);

      this.initialized = true;
      bridge.onSceneReady();
      // Emit initial frame immediately so paused/ready runs render crisply on first paint.
      this.syncFrame(performance.now());
    }

    update(): void {
      if (!this.initialized) return;
      this.syncFrame(performance.now());
    }

    private cleanupScene(): void {
      this.initialized = false;
      this.scale.off('resize', this.handleResize, this);
      this.sprites.clear();
      this.selectionRing = null;
      this.legacyGraphics = null;
    }

    private registerWalkAnimations(): void {
      const directions: FacingDirection[] = ['down', 'left', 'right', 'up'];
      for (const spec of Object.values(SPRITE_SHEET_REGISTRY)) {
        if (!this.textures.exists(spec.key)) continue;
        for (const dir of directions) {
          const animKey = `${spec.key}:walk-${dir}`;
          if (this.anims.exists(animKey)) continue;
          this.anims.create({
            key: animKey,
            frames: this.anims.generateFrameNumbers(spec.key, {
              frames: spriteWalkFrames(spec, dir),
            }),
            frameRate: spec.frameRate,
            repeat: -1,
          });
        }
      }
    }

    private buildTiledWorld(mapInfo: MapPublicView): void {
      const asset = resolveMapAssetSpec(mapInfo.map_id);
      const raw = this.cache.json.get(`tiled-raw:${mapInfo.map_id}`) as TiledMapData | undefined;
      if (!raw) {
        bridge.onSceneError(`无法解析地图文件 ${mapInfo.tiled_map_url}`);
        return;
      }

      const tilemapKey = `tilemap:${mapInfo.map_id}`;
      if (this.cache.tilemap.exists(tilemapKey)) {
        this.cache.tilemap.remove(tilemapKey);
      }
      const normalized = normalizeTiledMapData(raw, asset);
      this.cache.tilemap.add(tilemapKey, {
        format: PhaserLib.Tilemaps.Formats.TILED_JSON,
        data: normalized,
      });

      const map = this.make.tilemap({ key: tilemapKey });
      const tileset = map.addTilesetImage(
        asset.tilesetName,
        `tiles:${mapInfo.map_id}`,
        asset.tileWidth,
        asset.tileHeight,
        0,
        0,
      );
      if (!tileset) {
        bridge.onSceneError(`地图瓦片集 ${asset.tilesetName} 绑定失败`);
        return;
      }

      asset.renderLayers.forEach((layerName, index) => {
        const layer = map.createLayer(layerName, tileset, 0, 0);
        layer?.setDepth(index * 10);
      });

      // Subtle pixel pads at named interaction spots for spatial clarity.
      const spotMarkers = this.add.graphics();
      spotMarkers.setDepth(25);
      for (const spot of mapInfo.spots) {
        const { x, y } = spot.position;
        spotMarkers.fillStyle(0xf5e5b8, 0.55);
        spotMarkers.fillRect(Math.round(x - 5), Math.round(y - 3), 10, 6);
        spotMarkers.lineStyle(1, 0x294a52, 0.55);
        spotMarkers.strokeRect(Math.round(x - 5), Math.round(y - 3), 10, 6);
      }
    }

    private buildLegacyWorld(): void {
      this.legacyGraphics = this.add.graphics();
      this.legacyGraphics.setDepth(0);
      this.redrawLegacyWorld();
    }

    private redrawLegacyWorld(runOverride?: RunState): void {
      if (!this.legacyGraphics || bridge.mapInfo) return;
      const run = runOverride ?? bridge.run;
      const sig = `${run.run_id}:${run.routes.length}:${run.locations.map((l) => `${l.location_id}:${l.is_open}`).join(',')}`;
      if (sig === this.legacyRouteSignature) return;
      this.legacyRouteSignature = sig;

      const g = this.legacyGraphics;
      g.clear();
      // Pixel lawn backdrop
      g.fillStyle(0x86ba6d, 1);
      g.fillRect(0, 0, LEGACY_WIDTH, LEGACY_HEIGHT);
      g.lineStyle(1, 0x77ab5e, 0.45);
      for (let x = 0; x <= LEGACY_WIDTH; x += 32) {
        g.lineBetween(x, 0, x, LEGACY_HEIGHT);
      }
      for (let y = 0; y <= LEGACY_HEIGHT; y += 32) {
        g.lineBetween(0, y, LEGACY_WIDTH, y);
      }
      g.lineStyle(4, 0x294a52, 0.9);
      g.strokeRect(2, 2, LEGACY_WIDTH - 4, LEGACY_HEIGHT - 4);

      // Routes as warm pixel walkways
      for (const route of run.routes) {
        if (route.path.length < 2) continue;
        g.lineStyle(10, 0xbfb39a, 1);
        g.beginPath();
        g.moveTo(route.path[0].x, route.path[0].y);
        for (let i = 1; i < route.path.length; i += 1) {
          g.lineTo(route.path[i].x, route.path[i].y);
        }
        g.strokePath();

        g.lineStyle(6, 0xdcd2bc, 1);
        g.beginPath();
        g.moveTo(route.path[0].x, route.path[0].y);
        for (let i = 1; i < route.path.length; i += 1) {
          g.lineTo(route.path[i].x, route.path[i].y);
        }
        g.strokePath();
      }

      // Location plaza pads
      for (const loc of run.locations) {
        if (!loc.position) continue;
        const { x, y } = loc.position;
        g.fillStyle(loc.is_open ? 0xd4aa7c : 0xc97b74, 1);
        g.fillRect(Math.round(x - 18), Math.round(y - 12), 36, 24);
        g.lineStyle(2, 0x244750, 1);
        g.strokeRect(Math.round(x - 18), Math.round(y - 12), 36, 24);
      }
    }

    private setupCameraAndInput(): void {
      const cam = this.cameras.main;
      cam.setBackgroundColor('#243f46');
      cam.roundPixels = true;
      this.recomputeFitZoom(true);

      this.input.on('pointerdown', (pointer: Phaser.Input.Pointer) => {
        if (!pointer.leftButtonDown()) return;
        this.isDragging = true;
        this.didDrag = false;
        this.dragStartX = pointer.x;
        this.dragStartY = pointer.y;
        this.dragStartScrollX = cam.scrollX;
        this.dragStartScrollY = cam.scrollY;
      });

      this.input.on('pointermove', (pointer: Phaser.Input.Pointer) => {
        if (!this.isDragging || !pointer.isDown) return;
        const dx = pointer.x - this.dragStartX;
        const dy = pointer.y - this.dragStartY;
        if (!this.didDrag && Math.hypot(dx, dy) > DRAG_THRESHOLD_PX) {
          this.didDrag = true;
          if (bridge.followSelectedAgent) {
            bridge.onUserPanBreakFollow();
          }
        }
        if (this.didDrag) {
          cam.scrollX = this.dragStartScrollX - dx / cam.zoom;
          cam.scrollY = this.dragStartScrollY - dy / cam.zoom;
          this.clampCameraScroll();
        }
      });

      const stopDrag = () => {
        this.isDragging = false;
      };
      this.input.on('pointerup', stopDrag);
      this.input.on('pointerupoutside', stopDrag);

      this.input.on(
        'wheel',
        (pointer: Phaser.Input.Pointer, _objs: unknown, _dx: number, deltaY: number) => {
          const factor = deltaY > 0 ? 0.88 : 1.13;
          this.zoomAroundScreenPoint(pointer.x, pointer.y, cam.zoom * factor);
        },
      );
    }

    private handleResize(): void {
      if (!this.initialized) return;
      const prevFit = this.fitZoom;
      const cam = this.cameras.main;
      const wasAtFit = Math.abs(cam.zoom - prevFit) < 0.03;
      this.recomputeFitZoom(wasAtFit);
    }

    private recomputeFitZoom(applyFit: boolean): void {
      const cam = this.cameras.main;
      const vw = Math.max(1, cam.width);
      const vh = Math.max(1, cam.height);
      const fit = Math.min(vw / this.worldWidth, vh / this.worldHeight) * 0.96;
      this.fitZoom = clamp(fit, 0.25, 1.5);
      this.minZoom = Math.min(0.35, this.fitZoom * 0.85);
      if (applyFit) {
        cam.setZoom(this.fitZoom);
        cam.scrollX = this.worldWidth * 0.5 - vw * 0.5;
        cam.scrollY = this.worldHeight * 0.5 - vh * 0.5;
        this.clampCameraScroll();
      } else {
        cam.setZoom(clamp(cam.zoom, this.minZoom, MAX_ZOOM));
        this.clampCameraScroll();
      }
      this.emitZoomIfChanged();
    }

    private zoomAroundScreenPoint(screenX: number, screenY: number, targetZoom: number): void {
      const cam = this.cameras.main;
      const nextZoom = clamp(targetZoom, this.minZoom, MAX_ZOOM);
      if (Math.abs(nextZoom - cam.zoom) < 1e-4) return;
      const ox = cam.width * 0.5;
      const oy = cam.height * 0.5;
      // Analytical world point under cursor before zoom
      const wx = (screenX - ox) / cam.zoom + cam.scrollX + ox;
      const wy = (screenY - oy) / cam.zoom + cam.scrollY + oy;
      cam.setZoom(nextZoom);
      cam.scrollX = wx - ox - (screenX - ox) / nextZoom;
      cam.scrollY = wy - oy - (screenY - oy) / nextZoom;
      this.clampCameraScroll();
      this.emitZoomIfChanged();
    }

    private clampCameraScroll(): void {
      const cam = this.cameras.main;
      const ox = cam.width * 0.5;
      const oy = cam.height * 0.5;
      const visibleW = cam.width / cam.zoom;
      const visibleH = cam.height / cam.zoom;
      const padX = Math.max(64, visibleW * 0.15);
      const padY = Math.max(64, visibleH * 0.15);

      if (visibleW >= this.worldWidth + padX) {
        cam.scrollX = this.worldWidth * 0.5 - ox;
      } else {
        const minScrollX = -padX + visibleW * 0.5 - ox;
        const maxScrollX = this.worldWidth + padX - visibleW * 0.5 - ox;
        cam.scrollX = clamp(cam.scrollX, minScrollX, maxScrollX);
      }

      if (visibleH >= this.worldHeight + padY) {
        cam.scrollY = this.worldHeight * 0.5 - oy;
      } else {
        const minScrollY = -padY + visibleH * 0.5 - oy;
        const maxScrollY = this.worldHeight + padY - visibleH * 0.5 - oy;
        cam.scrollY = clamp(cam.scrollY, minScrollY, maxScrollY);
      }
    }

    private emitZoomIfChanged(): void {
      const zoom = this.cameras.main.zoom;
      const pct = Math.round(zoom * 100);
      if (pct !== this.lastZoomPercent) {
        this.lastZoomPercent = pct;
        bridge.onZoomChange(zoom);
      }
    }

    private worldToScreen(wx: number, wy: number): { x: number; y: number } {
      const cam = this.cameras.main;
      const ox = cam.width * 0.5;
      const oy = cam.height * 0.5;
      return {
        x: (wx - cam.scrollX - ox) * cam.zoom + ox,
        y: (wy - cam.scrollY - oy) * cam.zoom + oy,
      };
    }

    private processCameraCommand(poses: ResolvedAgentPose[]): void {
      const cmd = bridge.pendingCommand;
      if (!cmd || cmd.id === this.lastCommandId) return;
      this.lastCommandId = cmd.id;
      const cam = this.cameras.main;

      if (cmd.kind === 'reset') {
        this.recomputeFitZoom(true);
        return;
      }
      if (cmd.kind === 'zoom-in') {
        this.zoomAroundScreenPoint(cam.width * 0.5, cam.height * 0.5, cam.zoom * 1.25);
        return;
      }
      if (cmd.kind === 'zoom-out') {
        this.zoomAroundScreenPoint(cam.width * 0.5, cam.height * 0.5, cam.zoom * 0.8);
        return;
      }
      if (cmd.kind === 'focus-selected') {
        const selected = poses.find((p) => p.selected);
        if (!selected) return;
        const targetZoom = Math.max(cam.zoom, bridge.mapInfo ? 1.05 : 1.0);
        cam.setZoom(clamp(targetZoom, this.minZoom, MAX_ZOOM));
        cam.scrollX = selected.x - cam.width * 0.5;
        cam.scrollY = selected.y - cam.height * 0.5;
        this.clampCameraScroll();
        this.emitZoomIfChanged();
      }
    }

    private syncSprites(poses: ResolvedAgentPose[], frozen: boolean, animTimeScale: number): void {
      const activeIds = new Set<string>();
      const ring = this.selectionRing;
      ring?.clear();

      for (const pose of poses) {
        activeIds.add(pose.agentId);
        const spec = resolveSpriteSheetSpec(pose.spriteKey);
        let sprite = this.sprites.get(pose.agentId);

        if (!sprite || sprite.texture.key !== spec.key) {
          sprite?.destroy();
          sprite = this.add.sprite(pose.x, pose.y, spec.key, spriteIdleFrame(spec, pose.direction));
          sprite.setOrigin(0.5, 0.84);
          sprite.setInteractive({
            hitArea: new PhaserLib.Geom.Rectangle(-4, -4, spec.frameWidth + 8, spec.frameHeight + 8),
            hitAreaCallback: PhaserLib.Geom.Rectangle.Contains,
            useHandCursor: true,
          });
          const capturedId = pose.agentId;
          sprite.on('pointerup', () => {
            if (!this.didDrag) {
              bridge.onSelectAgent(capturedId);
            }
          });
          this.sprites.set(pose.agentId, sprite);
        }

        sprite.setPosition(pose.x, pose.y);
        sprite.setDepth(100 + pose.y);

        const animKey = `${spec.key}:walk-${pose.direction}`;
        sprite.anims.timeScale = animTimeScale;
        if (!frozen && pose.phase === 'moving' && this.anims.exists(animKey)) {
          if (sprite.anims.currentAnim?.key !== animKey) {
            sprite.anims.play(animKey, true);
          } else if (sprite.anims.isPaused) {
            sprite.anims.resume();
          } else if (!sprite.anims.isPlaying) {
            sprite.anims.play(animKey, true);
          }
        } else if (frozen && pose.moving) {
          // Freeze strictly on current animation frame when paused or offline mid-walk.
          if (sprite.anims.isPlaying) {
            sprite.anims.pause();
          } else if (!sprite.anims.currentAnim) {
            sprite.setFrame(spriteIdleFrame(spec, pose.direction));
          }
        } else {
          if (sprite.anims.isPlaying || sprite.anims.isPaused) {
            sprite.anims.stop();
          }
          sprite.setFrame(spriteIdleFrame(spec, pose.direction));
        }

        if (pose.selected && ring) {
          ring.setDepth(99 + pose.y);
          ring.lineStyle(2, 0xf2d388, 1);
          ring.strokeEllipse(pose.x, pose.y + 1, 26, 12);
          ring.lineStyle(1, 0x173e45, 0.9);
          ring.strokeEllipse(pose.x, pose.y + 1, 29, 15);
        }
      }

      // Remove sprites for agents no longer in the run.
      for (const [id, sprite] of this.sprites.entries()) {
        if (!activeIds.has(id)) {
          sprite.destroy();
          this.sprites.delete(id);
        }
      }
    }

    private syncFrame(nowMs: number): void {
      const step = bridge.motionEngine.step(
        nowMs,
        bridge.previewEmojiOverrides,
        bridge.previewActivityOverrides,
        bridge.replayDrive,
      );
      const activeRun = step.activeRun ?? bridge.run;
      const activeEvents = step.activeEvents ?? bridge.events;

      if (!bridge.mapInfo) {
        this.redrawLegacyWorld(activeRun);
      }

      this.syncSprites(step.poses, step.frozen, step.animTimeScale);
      this.processCameraCommand(step.poses);

      // Smooth camera follow on selected agent (unless user is dragging)
      if (bridge.followSelectedAgent && !this.isDragging) {
        const target = step.poses.find((p) => p.selected);
        if (target) {
          const cam = this.cameras.main;
          const desiredX = target.x - cam.width * 0.5;
          const desiredY = target.y - cam.height * 0.5;
          cam.scrollX += (desiredX - cam.scrollX) * FOLLOW_LERP;
          cam.scrollY += (desiredY - cam.scrollY) * FOLLOW_LERP;
          this.clampCameraScroll();
        }
      }

      if (activeEvents !== this.lastEventsRef) {
        this.lastEventsRef = activeEvents;
        this.indexedDialogueEvents = indexDialogueEvents(activeEvents, 80);
      }

      const bubbles = extractSpeechBubbles(
        this.indexedDialogueEvents,
        activeRun.agents,
        step.displayTimeMs,
        {
          previewEvents: bridge.replayDrive ? [] : bridge.previewEvents,
          selectedAgentId: bridge.selectedAgentId,
          maxBubbles: MAX_CONCURRENT_BUBBLES,
        },
      );

      // Refresh label definitions only when run locations / map change.
      const labelSig = `${activeRun.run_id}:${bridge.mapInfo?.map_id ?? 'legacy'}:${activeRun.locations.map((l) => `${l.location_id}:${l.is_open}:${l.notes?.length ?? 0}`).join(',')}`;
      if (labelSig !== this.lastLabelRunSignature) {
        this.lastLabelRunSignature = labelSig;
        this.labelsCache = buildMapLabels(activeRun, bridge.mapInfo);
      }

      // Notify React overlay structure ONLY when discrete content changes (never on 60fps x/y updates).
      const contentSig = buildOverlayContentSignature(step.poses, bubbles, labelSig);

      if (contentSig !== this.lastContentSignature) {
        this.lastContentSignature = contentSig;
        bridge.onOverlayContentChange({
          agents: step.poses.map((p) => ({
            agentId: p.agentId,
            name: p.name,
            emoji: p.emoji,
            activityDescription: p.activityDescription,
            selected: p.selected,
            spriteKey: p.spriteKey,
            tier: p.tier,
          })),
          bubbles,
          labels: this.labelsCache,
        });
      }

      // Same-frame screen projection for HTML/DOM overlay (zero lag).
      const cam = this.cameras.main;
      const vw = cam.width;
      const vh = cam.height;
      const compactZoom = cam.zoom < COMPACT_ZOOM_THRESHOLD;

      const showSpotLabels = !bridge.mapInfo || cam.zoom >= 0.82;
      const arenaObstacles: NameplateRect[] = [];
      const projectedLabels: ProjectedLabelOverlay[] = this.labelsCache.map((label) => {
        const pt = this.worldToScreen(label.worldX, label.worldY);
        const kindVisible = bridge.showLabels && (label.kind !== 'spot' || showSpotLabels || label.noteCount > 0);
        const inView = pt.x >= -120 && pt.x <= vw + 120 && pt.y >= -40 && pt.y <= vh + 40;
        const visible = kindVisible && inView;
        if (visible && label.kind === 'arena') {
          const box = estimateArenaLabelBox(label.text, compactZoom);
          arenaObstacles.push({
            x: pt.x - box.width / 2,
            y: pt.y - box.height / 2,
            width: box.width,
            height: box.height,
          });
        }
        return {
          id: label.id,
          screenX: pt.x,
          screenY: pt.y,
          visible,
        };
      });

      const poseScreenMap = new Map<string, { x: number; y: number; visible: boolean; nameplateVisible: boolean }>();
      const visibleNameplateInputs = [];
      for (const pose of step.poses) {
        const pt = this.worldToScreen(pose.x, pose.y);
        const visible = pt.x >= -80 && pt.x <= vw + 80 && pt.y >= -80 && pt.y <= vh + 80;
        const nameplateVisible = !compactZoom
          || bridge.showAllNameplates
          || pose.selected
          || pose.tier === 'core'
          || Boolean(pose.chattingWith);
        poseScreenMap.set(pose.agentId, { x: pt.x, y: pt.y, visible, nameplateVisible });
        if (visible && nameplateVisible) {
          const box = estimateNameplateBox(pose.name, compactZoom);
          visibleNameplateInputs.push({
            agentId: pose.agentId,
            anchorX: pt.x,
            anchorY: pt.y,
            width: box.width,
            height: box.height,
            selected: pose.selected,
            compact: compactZoom,
            hasOverheadBadge: Boolean(pose.emoji || pose.activityDescription),
            priority: pose.chattingWith ? 2 : pose.tier === 'core' ? 1 : 0,
          });
        }
      }

      const nameplatePlacements = resolveNameplateLayout(
        visibleNameplateInputs,
        { width: vw, height: vh },
        arenaObstacles,
      );
      const nameplateById = new Map(nameplatePlacements.map((p) => [p.agentId, p]));

      const projectedAgents: ProjectedAgentOverlay[] = step.poses.map((pose) => {
        const pt = poseScreenMap.get(pose.agentId)!;
        const placed = nameplateById.get(pose.agentId);
        return {
          agentId: pose.agentId,
          screenX: pt.x,
          screenY: pt.y,
          worldX: pose.x,
          worldY: pose.y,
          direction: pose.direction,
          phase: pose.phase,
          actionId: pose.actionId,
          spriteKey: pose.spriteKey,
          nameplateOffsetX: placed?.offsetX ?? 0,
          nameplateOffsetY: placed?.offsetY ?? 0,
          nameplateShifted: placed?.shifted ?? false,
          nameplateVisible: pt.nameplateVisible,
          visible: pt.visible,
        };
      });

      const bubbleInputs = bubbles
        .map((bubble) => {
          const anchor = poseScreenMap.get(bubble.agentId);
          if (!anchor) return null;
          const box = estimateBubbleBox(bubble.text, bubble.speakerName);
          return {
            bubble,
            input: {
              id: bubble.id,
              agentId: bubble.agentId,
              anchorX: anchor.x,
              anchorY: anchor.y,
              width: box.width,
              height: box.height,
              priority: bubble.agentId === bridge.selectedAgentId ? 2 : 1,
              startedAtMs: bubble.startedAtMs,
            },
          };
        })
        .filter((entry): entry is NonNullable<typeof entry> => entry !== null);

      const placements = resolveBubbleLayout(
        bubbleInputs.map((entry) => entry.input),
        { width: vw, height: vh },
      );
      const bubbleById = new Map(bubbleInputs.map((entry) => [entry.bubble.id, entry]));

      const projectedBubbles: ProjectedBubbleOverlay[] = placements.map((placed) => {
        const entry = bubbleById.get(placed.id)!;
        const anchorVisible = entry.input.anchorX >= -140 && entry.input.anchorX <= vw + 140
          && entry.input.anchorY >= -100 && entry.input.anchorY <= vh + 140;
        return {
          id: placed.id,
          agentId: placed.agentId,
          screenX: placed.x,
          screenY: placed.y,
          anchorX: entry.input.anchorX,
          anchorY: entry.input.anchorY,
          tailSide: placed.tailSide,
          opacity: entry.bubble.opacity,
          visible: anchorVisible,
        };
      });

      bridge.onFrameProjected({
        displayTimeMs: step.displayTimeMs,
        frozen: step.frozen,
        zoom: cam.zoom,
        viewportWidth: vw,
        viewportHeight: vh,
        agents: projectedAgents,
        bubbles: projectedBubbles,
        labels: projectedLabels,
      });
    }
  }

  return new CampusPhaserScene();
}
