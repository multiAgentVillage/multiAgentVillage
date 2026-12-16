import type { FacingDirection } from './types.ts';

export interface MapAssetSpec {
  mapId: string;
  tilesetName: string;
  tilesetImageUrl: string;
  embeddedMap?: TiledMapData;
  tileWidth: number;
  tileHeight: number;
  tilesetColumns: number;
  tileCount: number;
  renderLayers: readonly string[];
}

export interface SpriteSheetSpec {
  key: string;
  label: string;
  url: string;
  frameWidth: number;
  frameHeight: number;
  columns: number;
  directions: Record<FacingDirection, number>;
  idleColumn: number;
  walkColumnOrder: readonly number[];
  frameRate: number;
}

export interface TiledTilesetInput {
  firstgid: number;
  name: string;
  tilewidth: number;
  tileheight: number;
  tilecount: number;
  columns: number;
  margin?: number;
  spacing?: number;
  image?: string;
  imagewidth?: number;
  imageheight?: number;
  [key: string]: unknown;
}

export interface TiledMapData {
  width: number;
  height: number;
  tilewidth: number;
  tileheight: number;
  tilesets: TiledTilesetInput[];
  layers: unknown[];
  [key: string]: unknown;
}

const STANDARD_WALK_LAYOUT = {
  frameWidth: 32,
  frameHeight: 32,
  columns: 3,
  directions: { down: 0, left: 1, right: 2, up: 3 } as Record<FacingDirection, number>,
  idleColumn: 1,
  walkColumnOrder: [0, 1, 2, 1] as const,
  frameRate: 8,
};

export const MAP_ASSET_REGISTRY: Readonly<Record<string, MapAssetSpec>> = {
  'campus-grid-v1': {
    mapId: 'campus-grid-v1',
    tilesetName: 'campus-procedural-v1',
    tilesetImageUrl: '/maps/campus-grid-v1/tileset.png',
    tileWidth: 32,
    tileHeight: 32,
    tilesetColumns: 8,
    tileCount: 8,
    renderLayers: ['ground', 'walls', 'furniture'],
  },
};

const SPRITE_ENTRIES: ReadonlyArray<{ key: string; label: string }> = [
  { key: 'default', label: '默认学生' },
  { key: 'student-1', label: '学生 1（青蓝外套）' },
  { key: 'student-2', label: '学生 2（暖杏开衫）' },
  { key: 'student-3', label: '学生 3（姜黄卫衣）' },
  { key: 'student-4', label: '学生 4（雾蓝衬衫）' },
  { key: 'student-5', label: '学生 5（豆沙学院装）' },
  { key: 'student-6', label: '学生 6（橄榄夹克）' },
  { key: 'student-7', label: '学生 7（浅紫毛衣）' },
  { key: 'student-8', label: '学生 8（砖红棒球服）' },
  { key: 'student-9', label: '学生 9（海军蓝针织）' },
  { key: 'student-10', label: '学生 10（薄荷绿开衫）' },
  { key: 'student-11', label: '学生 11（焦糖棕风衣）' },
  { key: 'student-12', label: '学生 12（靛蓝工装）' },
  { key: 'student-13', label: '学生 13（珊瑚橙卫衣）' },
  { key: 'student-14', label: '学生 14（灰绿风衣）' },
  { key: 'student-15', label: '学生 15（梅子红学院装）' },
  { key: 'student-16', label: '学生 16（暖沙冲锋衣）' },
  { key: 'student-17', label: '学生 17（湖蓝衬衫）' },
  { key: 'student-18', label: '学生 18（奶油黄针织）' },
  { key: 'student-19', label: '学生 19（松柏绿运动服）' },
  { key: 'student-20', label: '学生 20（藕荷紫衬衫）' },
  { key: 'student-21', label: '学生 21（石墨灰西装）' },
  { key: 'student-22', label: '学生 22（晴空蓝开衫）' },
  { key: 'student-23', label: '学生 23（铁锈红工装）' },
  { key: 'student-24', label: '学生 24（苔藓绿马甲）' },
  { key: 'student-25', label: '学生 25（藏青毛衣）' },
];

export const SPRITE_SHEET_REGISTRY: Readonly<Record<string, SpriteSheetSpec>> = Object.fromEntries(
  SPRITE_ENTRIES.map(({ key, label }) => [
    key,
    {
      key,
      label,
      url: `/sprites/${key}.png`,
      ...STANDARD_WALK_LAYOUT,
    },
  ]),
);

export const AVAILABLE_SPRITE_OPTIONS = SPRITE_ENTRIES.map(({ key, label }) => ({
  value: key,
  label,
}));

export function resolveMapAssetSpec(mapId: string): MapAssetSpec {
  return MAP_ASSET_REGISTRY[mapId] ?? {
    mapId,
    tilesetName: 'campus-procedural-v1',
    tilesetImageUrl: `/maps/${encodeURIComponent(mapId)}/tileset.png`,
    tileWidth: 32,
    tileHeight: 32,
    tilesetColumns: 8,
    tileCount: 8,
    renderLayers: ['ground', 'walls', 'furniture'],
  };
}

export function resolveSpriteSheetSpec(spriteKey: string | null | undefined): SpriteSheetSpec {
  if (spriteKey && Object.hasOwn(SPRITE_SHEET_REGISTRY, spriteKey)) {
    return SPRITE_SHEET_REGISTRY[spriteKey];
  }
  return SPRITE_SHEET_REGISTRY.default;
}

export function spriteIdleFrame(spec: SpriteSheetSpec, direction: FacingDirection): number {
  return spec.directions[direction] * spec.columns + spec.idleColumn;
}

export function spriteWalkFrames(spec: SpriteSheetSpec, direction: FacingDirection): number[] {
  const rowOffset = spec.directions[direction] * spec.columns;
  return spec.walkColumnOrder.map((col) => rowOffset + col);
}

/**
 * Phaser 3 classifies Tiled tilesets without an `image` string as image collections,
 * causing `map.addTilesetImage()` to return null. Normalizing in memory lets us keep
 * Stage 1's `tiled.json` untouched while decoupling tileset PNG swaps via the registry.
 */
export function normalizeTiledMapData(raw: TiledMapData, asset: MapAssetSpec): TiledMapData {
  const tilesets = raw.tilesets.map((set) => {
    if (typeof set.image === 'string' && set.image.length > 0 && set.imagewidth && set.imageheight) {
      return set;
    }
    const columns = set.columns || asset.tilesetColumns;
    const tilecount = set.tilecount || asset.tileCount;
    const tilewidth = set.tilewidth || asset.tileWidth;
    const tileheight = set.tileheight || asset.tileHeight;
    const rows = Math.max(1, Math.ceil(tilecount / columns));
    return {
      ...set,
      image: asset.tilesetImageUrl,
      imagewidth: set.imagewidth ?? columns * tilewidth,
      imageheight: set.imageheight ?? rows * tileheight,
    };
  });
  return { ...raw, tilesets };
}
