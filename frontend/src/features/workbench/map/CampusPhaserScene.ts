import { tileAt } from '../../player/controls.ts';
import { GardenScene } from './GardenScene.ts';
import { frameAt, phase, bubbleCapacity, speechTier } from './garden-time.ts';
import type Phaser from 'phaser';
import { ObjectRenderer } from '../../world-objects/ObjectRenderer.ts';
import type { MapPublicView } from '../../../api/maps.ts';
import type { DomainEvent, RunState } from '../../../api/simulation.ts';
import {
  normalizeTiledMapData,
  resolveAllSpriteSheetSpecs,
  resolveMapAssetSpec,
  resolveMapSkinConfig,
  resolveSpriteSheetSpec,
  spriteIdleFrame,
  spriteWalkFrames,
} from './asset-registry.ts';
import type { LandmarkOverlaySpec, TiledMapData } from './asset-registry.ts';
import { activeSpots, campusLayers, groupsForMap, pointBounds, sharedPositions } from './campus-layout.ts';
import { drawCampusFloor } from './campus-floor.ts';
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
import { buildOverlayContentSignature, sanitizeDisplayEmoji } from './overlay-helpers.ts';
import type {
  CameraCommand,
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
    tier: 'core' | 'background' | 'player';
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
  pickingObject?: boolean;
  onWalk?: (x: number, y: number) => void;
  onObjectTile?: (x: number, y: number) => void;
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
const FOLLOW_TIME_MS = 95;

export const PHASER_DEPTH = {
  WATER: 5,
  MAP_BASE: 10,
  WATERFALL: 15,
  TILED_LAYER_BASE: 10,
  TILED_LAYER_STEP: 10,
  LANDMARK_BASE: 55,
  WORLD_OBJECTS_MIN: 70, // Reserved for Stage 8 ground world objects
  WORLD_OBJECTS_MAX: 89,
  SPOT_RING: 90,
  SELECTION_RING: 95,
  ENTITY_Y_BASE: 100, // 100 + worldY for Y-sorted agents & walk-under roofs/lintels
  MAP_FOREGROUND: 4900,
  DAY_NIGHT_MIN: 5000, // Reserved for Stage 7 day/night filter & night warm lights
  DAY_NIGHT_MAX: 5999,
} as const;

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

function buildMapLabels(run: RunState, mapInfo: MapPublicView | null, walls?: number[]): MapLabelModel[] {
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
  const spots = activeSpots(mapInfo, run);
  for (const spot of spots) {
    const list = arenaSpots.get(spot.arena_id) ?? [];
    list.push(spot.position);
    arenaSpots.set(spot.arena_id, list);
  }

  const labels: MapLabelModel[] = [];
  for (const group of groupsForMap(mapInfo, spots)) {
    // Keep the overview title over the same wall even when a run uses fewer spots.
    const all = mapInfo.spots.filter(s => s.sector_id === group.sector_id);
    const bounds = pointBounds(all);
    const outdoors = mapInfo.arenas.some(a => a.sector_id === group.sector_id && !a.indoor);
    let top = bounds.top - mapInfo.tile_size_px * 3;
    if (walls && !outdoors) {
      const first = all.find(s => s.position.y === bounds.top)!.tile;
      for (let y = first.y - 1; y > 0; --y) {
        if (walls[y * mapInfo.width_tiles + first.x]) {
          top = (y + 0.25) * mapInfo.tile_size_px;
          break;
        }
      }
    }
    labels.push({
      id: `sector:${group.sector_id}`, kind: 'sector', text: group.name,
      worldX: (bounds.left + bounds.right) / 2,
      worldY: outdoors ? (bounds.top + bounds.bottom) / 2 : Math.max(30, top),
      noteCount: 0, isOpen: true,
    });
  }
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

  for (const spot of spots) {
    const meta = notesByLocation.get(spot.location_id);
    labels.push({
      id: `spot:${spot.location_id}`,
      text: spot.name,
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
    private garden?:GardenScene;
    private skin=bridge.mapInfo?resolveMapSkinConfig(bridge.mapInfo.map_id):null;
    private marker:Phaser.GameObjects.Graphics|null=null;
    private worldWidth = LEGACY_WIDTH;
    private worldHeight = LEGACY_HEIGHT;
    private minZoom = 0.35;
    private fitZoom = 1;
    private sprites = new Map<string, Phaser.GameObjects.Sprite>();
    private ambientAnimSprites: Phaser.GameObjects.Sprite[] = [];
    private selectionRing: Phaser.GameObjects.Graphics | null = null;
    private legacyGraphics: Phaser.GameObjects.Graphics | null = null;
    private legacyRouteSignature = '';
    private lastCommandId = -1;
    private lastContentSignature = '';
    private lastZoomPercent = -1;
    private labelsCache: MapLabelModel[] = [];
    private walls?: number[];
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
    private frameTime = 0;
    private spotStart=0;
    private hoverId='';
    private insetRight=0;
    private folioRect:{x:number;y:number;width:number;height:number}|null=null;
    private readonly reduced=window.matchMedia('(prefers-reduced-motion: reduce)');
    private focusedSpot: string | null = null;
    private objectRenderer?: ObjectRenderer;
    private spotRing: Phaser.GameObjects.Graphics | null = null;

    constructor() {
      super({ key: 'CampusPhaserScene' });
    }

    preload(): void {
      const mapInfo = bridge.mapInfo;
      if (mapInfo) {
        const asset = resolveMapAssetSpec(mapInfo.map_id);
        const mapSkin = resolveMapSkinConfig(mapInfo.map_id);
        this.worldWidth = mapInfo.width_tiles * mapInfo.tile_size_px;
        this.worldHeight = mapInfo.height_tiles * mapInfo.tile_size_px;

        if (mapSkin) {
          if(mapSkin.lighting?.url)this.load.image('garden-light-masks',mapSkin.lighting.url);
          if(mapSkin.pose_url)this.load.spritesheet('garden-poses',mapSkin.pose_url,{frameWidth:40,frameHeight:40});
          if(mapSkin.ambient)this.load.spritesheet('garden-ambient',mapSkin.ambient,{frameWidth:128,frameHeight:128});
          this.load.image(`hana-base:${mapInfo.map_id}`, mapSkin.base_url);
          if (mapSkin.foreground_url) {
            this.load.image(`hana-fg:${mapInfo.map_id}`, mapSkin.foreground_url);
          }
          if (mapSkin.water_frames_url) {
            this.load.spritesheet(`hana-water:${mapInfo.map_id}`, mapSkin.water_frames_url, {
              frameWidth: mapInfo.tile_size_px,
              frameHeight: mapInfo.tile_size_px,
            });
          }
          if (mapSkin.waterfall_frames_url) {
            this.load.spritesheet(`hana-waterfall:${mapInfo.map_id}`, mapSkin.waterfall_frames_url, {
              frameWidth: mapSkin.waterfall_frame_width ?? 64,
              frameHeight: mapSkin.waterfall_frame_height ?? 128,
            });
          }
          this.queueLandmarkAssets(mapSkin.landmarks ?? asset.landmarks ?? []);
        } else {
          this.load.image(`tiles:${mapInfo.map_id}`, asset.tilesetImageUrl);
          this.load.json(`tiled-raw:${mapInfo.map_id}`, asset.embeddedMap ?? mapInfo.tiled_map_url);
          this.queueLandmarkAssets(asset.landmarks ?? []);
        }
      } else {
        this.worldWidth = LEGACY_WIDTH;
        this.worldHeight = LEGACY_HEIGHT;
      }

      for (const spec of resolveAllSpriteSheetSpecs()) {
        this.load.spritesheet(spec.key, spec.url, {
          frameWidth: spec.frameWidth,
          frameHeight: spec.frameHeight,
        });
      }

      this.load.on('loaderror', (file: { key?: string; src?: string }) => {
        if(file.key==='garden-poses')return;
        if(file.key==='garden-ambient'&&this.skin?.still&&this.skin?.still_fg){
          this.load.image('still-base',this.skin.still);
          this.load.image('still-fg',this.skin.still_fg);return;
        }
        bridge.onSceneError(`素材加载失败：${file.src ?? file.key ?? '未知资源'}`);
      });
    }

    private queueLandmarkAssets(landmarks: readonly LandmarkOverlaySpec[]): void {
      for (const lm of landmarks) {
        this.load.image(`landmark-base:${lm.id}`, lm.base_url);
        if (lm.foreground_url) {
          this.load.image(`landmark-fg:${lm.id}`, lm.foreground_url);
        }
      }
    }

    private placeLandmarkSprites(mapInfo: MapPublicView, landmarks: readonly LandmarkOverlaySpec[]): void {
      const tilePx = mapInfo.tile_size_px;
      for (const lm of landmarks) {
        const px = lm.tile_x * tilePx;
        const py = lm.tile_y * tilePx;
        const baseKey = `landmark-base:${lm.id}`;
        if (this.textures.exists(baseKey)) {
          this.add.image(px, py, baseKey).setOrigin(0, 0).setDepth(PHASER_DEPTH.LANDMARK_BASE);
        }
        if (lm.foreground_url) {
          const fgKey = `landmark-fg:${lm.id}`;
          if (this.textures.exists(fgKey)) {
            const depthY = lm.foreground_depth_y ?? (lm.tile_y + lm.height_tiles) * tilePx;
            this.add.image(px, py, fgKey)
              .setOrigin(0, 0)
              .setDepth(PHASER_DEPTH.ENTITY_Y_BASE + depthY);
          }
        }
      }
    }

    create(): void {
      this.marker=this.add.graphics().setDepth(5200);

      if (bridge.mapInfo) {
        this.buildTiledWorld(bridge.mapInfo);
        if(this.skin?.lighting)this.garden=new GardenScene(this,this.skin,this.worldWidth,this.worldHeight);
      } else {
        this.buildLegacyWorld();
      }

      this.selectionRing = this.add.graphics();
      this.selectionRing.setDepth(PHASER_DEPTH.SELECTION_RING);
      this.spotRing = this.add.graphics().setDepth(PHASER_DEPTH.SPOT_RING);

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
      this.garden=undefined;this.marker=null;
      this.sprites.clear();
      this.ambientAnimSprites = [];
      this.selectionRing = null;
      this.spotRing = null;
      this.objectRenderer?.reset();
      this.objectRenderer = undefined;
      this.legacyGraphics = null;
    }

    private buildTiledWorld(mapInfo: MapPublicView): void {
      const asset = resolveMapAssetSpec(mapInfo.map_id);
      const mapSkin = resolveMapSkinConfig(mapInfo.map_id);

      if (mapSkin) {
        const tilePx = mapInfo.tile_size_px;
        const waterKey = `hana-water:${mapInfo.map_id}`;
        if (this.textures.exists(waterKey) && mapSkin.water_tiles.length > 0) {
          for (const [tx, ty] of mapSkin.water_tiles) {
            const tileSprite = this.add
              .sprite(tx * tilePx, ty * tilePx, waterKey, 0)
              .setOrigin(0, 0)
              .setDepth(PHASER_DEPTH.WATER);

            this.ambientAnimSprites.push(tileSprite);
          }
        }

        const baseKey = `hana-base:${mapInfo.map_id}`;
        if (this.textures.exists(baseKey)) {
          this.add.image(0, 0, this.textures.exists('still-base')?'still-base':baseKey).setOrigin(0, 0).setDepth(PHASER_DEPTH.MAP_BASE);
        }

        const waterfallKey = `hana-waterfall:${mapInfo.map_id}`;
        if (mapSkin.waterfall_tile && this.textures.exists(waterfallKey)) {
          const [wx, wy] = mapSkin.waterfall_tile;
          const wfSprite = this.add
            .sprite(wx * tilePx, wy * tilePx, waterfallKey, 0)
            .setOrigin(0, 0)
            .setDepth(PHASER_DEPTH.WATERFALL);

          this.ambientAnimSprites.push(wfSprite);
        }

        this.placeLandmarkSprites(mapInfo, mapSkin.landmarks ?? asset.landmarks ?? []);

        const fgKey = `hana-fg:${mapInfo.map_id}`;
        if (mapSkin.foreground_url && this.textures.exists(fgKey)) {
          this.add.image(0, 0, this.textures.exists('still-fg')?'still-fg':fgKey).setOrigin(0, 0).setDepth(PHASER_DEPTH.MAP_FOREGROUND);
        }
        return;
      }

      const raw = this.cache.json.get(`tiled-raw:${mapInfo.map_id}`) as TiledMapData | undefined;
      if (!raw) {
        bridge.onSceneError(`无法解析地图文件 ${mapInfo.tiled_map_url}`);
        return;
      }

      if (mapInfo.map_id === 'campus-grid-v1') {
        try {
          const layers = campusLayers(raw, mapInfo);
          this.walls = layers.walls;
          const key = `floor:${mapInfo.map_id}:${mapInfo.version}`;
          if (!this.textures.exists(key)) {
            const floor = this.textures.createCanvas(key, this.worldWidth, this.worldHeight);
            if (!floor) throw new Error('无法创建地图画布');
            const sheet = this.textures.get(`tiles:${mapInfo.map_id}`).getSourceImage() as HTMLImageElement;
            drawCampusFloor(floor.getContext(), sheet, raw, {
              ...mapInfo, spots: activeSpots(mapInfo, bridge.run),
            }, layers);
            floor.refresh();
          }
          this.add.image(0, 0, key).setOrigin(0).setDepth(0);
        } catch (err) {
          bridge.onSceneError(err instanceof Error ? err.message : '地图资源加载失败');
        }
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
        layer?.setDepth(PHASER_DEPTH.TILED_LAYER_BASE + index * PHASER_DEPTH.TILED_LAYER_STEP);
      });

      this.placeLandmarkSprites(mapInfo, asset.landmarks ?? []);

      // Subtle pixel pads at named interaction spots for spatial clarity.
      const spotMarkers = this.add.graphics();
      spotMarkers.setDepth(45);
      for (const spot of activeSpots(mapInfo, bridge.run)) {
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
        this.game.canvas.dataset.hit='no';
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
          this.game.canvas.dataset.hit='yes';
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
      this.input.on('pointerup', (p: Phaser.Input.Pointer, hits: unknown[] = []) => {
        const info = bridge.mapInfo;
        if (info && this.isDragging && !this.didDrag && bridge.onWalk && !bridge.pickingObject) {
          if (hits.length === 0 && p.button === 0 && this.game.canvas.dataset.hit !== 'yes') {
            const world = cam.getWorldPoint(p.x, p.y);
            const tile = tileAt(world.x, world.y, info);
            if (tile) bridge.onWalk(tile.x, tile.y);
          }
        } else if (info && this.isDragging && !this.didDrag && bridge.onObjectTile) {
          const world = cam.getWorldPoint(p.x, p.y);
          const tile = this.objectRenderer?.hit(world.x, world.y, bridge.pickingObject);
          if (tile && (bridge.pickingObject || hits.length === 0)) {
            this.game.canvas.dataset.hit = 'yes';
            bridge.onObjectTile(tile.x, tile.y);
          }
        }
        stopDrag();
      });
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
      this.fitZoom = clamp(fit, 0.07, 1.5);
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
      const padX = Math.max(96, visibleW * 0.18, this.folioRect ? (this.folioRect.width * 0.5) / cam.zoom : 0);
      const padY = Math.max(80, visibleH * 0.16);
      const extraRight = this.insetRight / cam.zoom;

      if (visibleW >= this.worldWidth + padX + extraRight) {
        cam.scrollX = this.worldWidth * 0.5 - ox + extraRight * 0.5;
      } else {
        const minScrollX = -padX + visibleW * 0.5 - ox;
        const maxScrollX = this.worldWidth + padX + extraRight - visibleW * 0.5 - ox;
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
      if (cmd.kind !== 'zoom-in' && cmd.kind !== 'zoom-out') {
        this.spotRing?.clear();
        this.focusedSpot = null;
      }

      if (cmd.kind === 'sector' || cmd.kind === 'locate') {
        const info = bridge.mapInfo;
        if (!info) return;
        const spots = activeSpots(info, bridge.run).filter(s => cmd.kind === 'sector'
          ? s.sector_id === cmd.sectorId : s.location_id === cmd.locationId);
        if (!spots.length) return;
        const tile = info.tile_size_px;
        const bounds = pointBounds(spots.flatMap(spot => [
          { position: spot.position },
          ...(spot.slots ?? []).map(slot => ({
            position: { x: (slot.x + .5) * tile, y: (slot.y + .5) * tile },
          })),
        ]));
        const x = (bounds.left + bounds.right) / 2;
        const y = (bounds.top + bounds.bottom) / 2;
        const pad = (cmd.kind === 'locate' ? 4 : 10) * tile;
        const openW = Math.max(120, cam.width - this.insetRight);
        const fit = Math.min(openW / (bounds.right - bounds.left + pad),
          cam.height / (bounds.bottom - bounds.top + pad));
        cam.setZoom(clamp(cmd.kind === 'locate' ? Math.min(1.55, fit) : fit, this.fitZoom, MAX_ZOOM));
        cam.scrollX = x - cam.width / 2 + this.insetRight / (2 * cam.zoom);
        cam.scrollY = y - cam.height / 2;
        if (cmd.kind === 'locate') {
          this.focusedSpot = cmd.locationId;
          this.spotStart=performance.now();
          this.spotRing?.lineStyle(5, 0x204543).strokeCircle(spots[0].position.x, spots[0].position.y, 22)
            .lineStyle(3, 0xffda6a).strokeCircle(spots[0].position.x, spots[0].position.y, 22);
        }
        this.clampCameraScroll();
        this.emitZoomIfChanged();
        return;
      }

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
        cam.scrollX = selected.x - cam.width * 0.5 + this.insetRight / (2 * cam.zoom);
        cam.scrollY = selected.y - cam.height * 0.5;
        this.clampCameraScroll();
        this.emitZoomIfChanged();
      }
    }

    private syncAmbientAnimations(ms:number): void {
      if(!this.skin)return;
      const water=frameAt(ms,this.skin.water_frame_count,this.skin.water_fps);
      const waterfall=frameAt(ms,this.skin.waterfall_frame_count??4,this.skin.waterfall_fps??7);
      for(const sprite of this.ambientAnimSprites){
        const frame=sprite.texture.key.startsWith('hana-waterfall')?waterfall:water;
        if(Number(sprite.frame.name)!==frame)sprite.setFrame(frame);
      }
    }

    private syncSprites(poses:ResolvedAgentPose[], run:RunState, ms:number, counts:Map<string,number>):void {
      const mark=this.marker?.clear();
      const reduced=this.reduced.matches;
      const activeIds = new Set<string>();
      const ring = this.selectionRing;
      ring?.clear();

      for (const pose of poses) {
        activeIds.add(pose.agentId);
        const spec = resolveSpriteSheetSpec(pose.spriteKey);
        let sprite = this.sprites.get(pose.agentId);

        if (!sprite) {

          sprite = this.add.sprite(pose.x, pose.y, spec.key, spriteIdleFrame(spec, pose.direction));
          sprite.setOrigin(0.5, 0.84);
          sprite.setInteractive({
            hitArea: new PhaserLib.Geom.Rectangle(-4, -4, spec.frameWidth + 8, spec.frameHeight + 8),
            hitAreaCallback: PhaserLib.Geom.Rectangle.Contains,
            useHandCursor: true,
          });
          const capturedId = pose.agentId;
          sprite.on('pointerup', () => {
            if (!this.didDrag && !bridge.pickingObject) {
              this.game.canvas.dataset.hit='yes';
              bridge.onSelectAgent(capturedId);
            }
          });
          sprite.on('pointerover',()=>{this.hoverId=capturedId});
          sprite.on('pointerout',()=>{if(this.hoverId===capturedId)this.hoverId=''});
          this.sprites.set(pose.agentId, sprite);
        }

        sprite.setPosition(pose.x, pose.y);
        if (bridge.mapInfo?.map_id === 'campus-grid-v1') {
          sprite.setScale(clamp(0.92 / this.cameras.main.zoom, 1, 2.8));
        }
        sprite.setDepth(PHASER_DEPTH.ENTITY_Y_BASE + pose.y + (pose.selected || counts.has(pose.agentId) ? 0.5 : 0));

        const agent=run.agents.find(a=>a.agent_id===pose.agentId);
        const offset=this.skin?.idle?.[spec.key];
        const delay=phase(pose.agentId);
        const slot=!pose.moving && Number.isInteger((pose.x-16)/32) && Number.isInteger((pose.y-16)/32)
          ? this.skin?.poses?.[Math.floor(pose.x/32)+','+Math.floor(pose.y/32)] : undefined;
        const seat=slot && (!slot.location || slot.location===agent?.location_id) ? slot : undefined;
        const sleeping=agent?.is_sleeping===true;
        const lying=sleeping && seat?.kind==='bed';
        sprite.setAngle(0).setOrigin(.5,.84);
        if(offset!=null && this.textures.exists('garden-poses') && (!pose.moving||sleeping)){
          const facing=seat && (!pose.chattingWith || sleeping) ? seat.facing : pose.direction;
          const row=lying?0:spec.directions[facing];
          const style=lying?2:sleeping?3:seat && seat.kind!=='bed'?1:0;
          const f=offset+16*style+row*4+frameAt(reduced?0:ms,4,sleeping?1:2,delay);
          sprite.setTexture('garden-poses',f);
          if(lying){
            const [dx,dy]=seat.head;
            const [sx,sy]=seat.sleep??[pose.x+dx*6,pose.y-10+dy*4];
            sprite.setOrigin(.5,.60).setAngle(dx*90).setPosition(sx,sy);
          }else if(seat && seat.kind!=='bed'){
            const lift = {sofa: 1, bench: 3, auditorium_seat: 5, chair: 4}[seat.kind] ?? 2;
            sprite.setY(pose.y-lift);
          }
          if(sleeping && !reduced && mark && this.cameras.main.zoom>=.69 && (ms+delay)%6000<2650){
            const [dx,dy]=lying?seat.head:[0,-1];
            const [bx,by]=lying&&seat.sleep?seat.sleep:[pose.x,pose.y-12];
            const hx=bx+dx*12;
            const y=by+dy*12-14-Math.floor(((ms+delay)%6000)/300);
            mark.lineStyle(2,0xffedba,.95);
            for(const [zx,zy,n] of [[6,0,4],[12,-8,6],[21,-17,8]]){
              const x=hx+zx;
              mark.beginPath().moveTo(x,y+zy).lineTo(x+n,y+zy).lineTo(x,y+zy+n).lineTo(x+n,y+zy+n).strokePath();
            }
          }
        }else{
          const frames=spriteWalkFrames(spec,pose.direction);
          sprite.setTexture(spec.key,pose.moving?frames[frameAt(ms,frames.length,spec.frameRate)]:spriteIdleFrame(spec,pose.direction));
        }
        if(mark&&bridge.selectedAgentId&&pose.chattingWith===bridge.selectedAgentId){
          mark.lineStyle(2,0xffce60,.85).strokeEllipse(pose.x,pose.y,28,11);
        }
        if(pose.selected&&mark)mark.fillStyle(0xffd264).fillTriangle(pose.x-6,pose.y-47,pose.x+6,pose.y-47,pose.x,pose.y-40);
        if (pose.selected && ring) {
          ring.setDepth(PHASER_DEPTH.SELECTION_RING);
          const scale = sprite.scaleX;
          ring.lineStyle(3 * scale, 0x173e45, 0.9);
          ring.strokeEllipse(pose.x, pose.y + 1, 28 * scale, 12 * scale);
          ring.lineStyle(1.8 * scale, 0xffdf82, 1);
          ring.strokeEllipse(pose.x, pose.y + 1, 28 * scale, 12 * scale);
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
      if (!this.initialized || !this.game?.canvas || !this.cameras?.main) return;
      const renderer = this.game.renderer as { gl?: WebGLRenderingContext | null } | undefined;
      if (renderer?.gl?.isContextLost?.()) return;
      const step = bridge.motionEngine.step(
        nowMs,
        bridge.previewEmojiOverrides,
        bridge.previewActivityOverrides,
        bridge.replayDrive,
      );
      const activeRun = step.activeRun ?? bridge.run;
      if (bridge.onObjectTile || activeRun.world_objects?.length || this.objectRenderer) {
        this.objectRenderer ??= new ObjectRenderer();
        this.objectRenderer.sync(bridge.mapInfo, activeRun.world_objects,
          () => this.add.graphics().setDepth(PHASER_DEPTH.WORLD_OBJECTS_MIN));
      }
      const activeEvents = step.activeEvents ?? bridge.events;

      if (!bridge.mapInfo) {
        this.redrawLegacyWorld(activeRun);
      }

      const folioEl = this.game.canvas.closest('.with-panel')?.querySelector('.folio') as HTMLElement | null;
      if (folioEl) {
        const canvasRect = this.game.canvas.getBoundingClientRect();
        const fr = folioEl.getBoundingClientRect();
        this.folioRect = {
          x: Math.round(fr.left - canvasRect.left),
          y: Math.round(fr.top - canvasRect.top),
          width: Math.round(fr.width),
          height: Math.round(fr.height),
        };
        this.insetRight = folioEl.dataset.floating === 'true'
          ? 0
          : Math.max(0, Math.round(canvasRect.right - fr.left));
      } else {
        this.folioRect = null;
        this.insetRight = 0;
      }
      this.processCameraCommand(step.poses);
      if(this.spotRing && this.focusedSpot){
        this.spotRing.setAlpha(Math.max(0,1-(nowMs-this.spotStart)/1700));
      }
      const counts = bridge.mapInfo ? sharedPositions(step.poses) : new Map<string, number>();
      this.syncAmbientAnimations(step.displayTimeMs);
      this.syncSprites(step.poses,activeRun,step.displayTimeMs,counts);
      this.garden?.draw(activeRun,step.poses,step.displayTimeMs,nowMs-this.frameTime,nowMs);
      const elapsed = nowMs - this.frameTime;
      this.frameTime = nowMs;

      // Smooth camera follow on selected agent (unless user is dragging)
      if (bridge.followSelectedAgent && !this.isDragging) {
        const target = step.poses.find((p) => p.selected);
        if (target) {
          const cam = this.cameras.main;
          const desiredX = target.x - cam.width * 0.5 + this.insetRight / (2 * cam.zoom);
          const desiredY = target.y - cam.height * 0.5;
          const blend = step.frozen ? 1 : 1 - Math.exp(-elapsed / FOLLOW_TIME_MS);
          if(Math.abs(desiredX-cam.scrollX)*cam.zoom>9)cam.scrollX += (desiredX - cam.scrollX) * blend;
          if(Math.abs(desiredY-cam.scrollY)*cam.zoom>8)cam.scrollY += (desiredY - cam.scrollY) * blend;
          this.clampCameraScroll();
        }
      }

      if (activeEvents !== this.lastEventsRef) {
        this.lastEventsRef = activeEvents;
        this.indexedDialogueEvents = indexDialogueEvents(activeEvents, 80);
      }

      const viewport=this.cameras.main;
      const freeRight=Math.max(1,viewport.width-this.insetRight);
      const freeWidth=freeRight;
      const inView=new Set(step.poses.filter(p=>{
        const point=this.worldToScreen(p.x,p.y);
        if(point.x<0||point.x>=viewport.width||point.y<0||point.y>=viewport.height)return false;
        const fr=this.folioRect;
        if(fr && point.x>=fr.x && point.x<=fr.x+fr.width && point.y>=fr.y && point.y<=fr.y+fr.height)return false;
        return true;
      }).map(p=>p.agentId));
      const bubbles = extractSpeechBubbles(
        this.indexedDialogueEvents,
        activeRun.agents,
        step.displayTimeMs,
        {
          previewEvents: bridge.replayDrive ? [] : bridge.previewEvents,
          selectedAgentId: bridge.selectedAgentId,
          maxBubbles: Math.min(MAX_CONCURRENT_BUBBLES,bubbleCapacity(freeWidth,viewport.height,viewport.zoom)),
          inView,
        },
      ).map(b=>speechTier(b,viewport.zoom));

      // Refresh label definitions only when run locations / map change.
      const labelSig = `${activeRun.run_id}:${bridge.mapInfo?.map_id ?? 'legacy'}:${activeRun.locations.map((l) => `${l.location_id}:${l.name}:${l.is_open}:${l.notes?.length ?? 0}`).join(',')}`;
      if (labelSig !== this.lastLabelRunSignature) {
        this.lastLabelRunSignature = labelSig;
        this.labelsCache = buildMapLabels(activeRun, bridge.mapInfo, this.walls);
      }

      // Notify React overlay structure ONLY when discrete content changes (never on 60fps x/y updates).
      const contentSig = buildOverlayContentSignature(step.poses, bubbles, labelSig)+
        activeRun.agents.map(a=>a.activity_role??'').join(',')+
        bubbles.map(b=>`${b.compactIcon?'1':'0'}:${b.text}`).join('|');

      if (contentSig !== this.lastContentSignature) {
        this.lastContentSignature = contentSig;
        bridge.onOverlayContentChange({
          agents: step.poses.map((p) => {
            const role = activeRun.agents.find((a) => a.agent_id === p.agentId)?.activity_role;
            const cleanEmoji = sanitizeDisplayEmoji(p.emoji);
            return {
              agentId: p.agentId,
              name: p.name,
              emoji: role === 'host' ? '🎙' : role === 'participant' ? (cleanEmoji ?? '◈') : cleanEmoji,
              activityDescription: p.activityDescription,
              selected: p.selected,
              spriteKey: p.spriteKey,
              tier: p.tier,
            };
          }),
          bubbles,
          labels: this.labelsCache,
        });
      }

      // Same-frame screen projection for HTML/DOM overlay (zero lag).
      const cam = this.cameras.main;
      const vw = cam.width;
      const vh = cam.height;
      const compactZoom = cam.zoom < COMPACT_ZOOM_THRESHOLD;

      const overview = cam.zoom < 0.69;
      const showSpotLabels = !bridge.mapInfo || cam.zoom >= 1.05;
      const arenaObstacles: NameplateRect[] = [];
      const people = step.poses.map(p => this.worldToScreen(p.x, p.y));
      const projectedLabels: ProjectedLabelOverlay[] = this.labelsCache.map((label) => {
        const pt = this.worldToScreen(label.worldX, label.worldY);
        const pinned = label.id === `spot:${this.focusedSpot}`;
        if (pinned) pt.y += 16;
        const kindVisible = bridge.showLabels && (label.kind !== 'sector' || overview)
          && (label.kind !== 'arena' || !overview)
          && (label.kind !== 'spot' || showSpotLabels || label.noteCount > 0 || pinned);
        const box = estimateArenaLabelBox(label.text, compactZoom);
        const inView = pt.x >= box.width/2 && pt.x <= freeRight - box.width/2
          && pt.y >= box.height/2 && pt.y <= vh-box.height/2;
        const obscures = kindVisible && inView && !pinned && (label.kind === 'spot' || label.kind === 'arena') && !label.noteCount
          && people.some(person => Math.abs(pt.x - person.x) < 16 + box.width/2
            && pt.y > person.y - 40 && pt.y < person.y + 18);
        const visible = kindVisible && inView && !obscures;
        if (visible && label.kind !== 'legacy') {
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

      const bubbleSpeakerIds = new Set(bubbles.map((b) => b.agentId));
      const agentSummaryById = new Map(activeRun.agents.map((a) => [a.agent_id, a]));
      const poseScreenMap = new Map<string, { x: number; y: number; visible: boolean; nameplateVisible: boolean; badgeVisible: boolean }>();
      const visibleNameplateInputs = [];
      for (const [index, pose] of step.poses.entries()) {
        const pt = people[index];
        const visible = pt.x >= 0 && pt.x <= vw && pt.y >= 0 && pt.y <= vh + 18;
        if (visible) arenaObstacles.push({ x: pt.x - 9, y: pt.y - 23, width: 18, height: 23 });
        const summary = agentSummaryById.get(pose.agentId);
        const isHost = summary?.activity_role === 'host';
        const isSleeping = summary?.is_sleeping === true;
        const isSpeaking = bubbleSpeakerIds.has(pose.agentId);
        const badgeVisible = !isSleeping && !isSpeaking && (!overview || pose.selected || isHost);
        const nameplateVisible = !compactZoom
          || bridge.showAllNameplates
          || pose.selected
          || pose.tier === 'player'
          || this.hoverId===pose.agentId || isSpeaking
          || isHost
          || Boolean(pose.chattingWith);
        poseScreenMap.set(pose.agentId, { x: pt.x, y: pt.y, visible, nameplateVisible, badgeVisible });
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
            hasOverheadBadge: badgeVisible && Boolean(sanitizeDisplayEmoji(pose.emoji) || pose.activityDescription),
            priority: pose.chattingWith ? 2 : pose.tier !== 'background' ? 1 : 0,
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
          badgeVisible: pt.badgeVisible,
          sharedCount: counts.get(pose.agentId),
          visible: pt.visible,
        };
      });

      const bubbleInputs = bubbles
        .map((bubble) => {
          const anchor = poseScreenMap.get(bubble.agentId);
          if (!anchor) return null;
          const box = estimateBubbleBox(bubble.text, bubble.speakerName, freeWidth, {
            compactIcon: bubble.compactIcon,
          });
          return {
            bubble,
            input: {
              id: bubble.id,
              agentId: bubble.agentId,
              anchorX: anchor.x,
              anchorY: anchor.y,
              width: box.width,
              height: box.height,
              priority: bubble.agentId === bridge.selectedAgentId ? 3 : bubble.isPublic ? 2 : 1,
              startedAtMs: bubble.startedAtMs,
            },
          };
        })
        .filter((entry): entry is NonNullable<typeof entry> => entry !== null);

      const placements = resolveBubbleLayout(
        bubbleInputs.map((entry) => entry.input),
        { width: vw, height: vh },
        [...nameplatePlacements.map((placement) => placement.rect),
          ...(this.folioRect ? [{ x: this.folioRect.x - 6, y: this.folioRect.y - 6, width: this.folioRect.width + 12, height: this.folioRect.height + 12 }] : []),
          ...(this.game.canvas.closest('.game')?[{x:0,y:0,width:vw,height:72},
            {x:0,y:vh-(bridge.replayDrive?145:64),width:vw,height:bridge.replayDrive?145:64}]:[])],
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
          width: placed.width,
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
