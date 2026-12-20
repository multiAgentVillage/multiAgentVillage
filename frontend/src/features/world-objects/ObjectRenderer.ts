import type Phaser from 'phaser';
import type { MapPublicView } from '../../api/maps.ts';
import type { WorldObject } from './types.ts';

type Grid = Pick<MapPublicView, 'width_tiles' | 'height_tiles' | 'tile_size_px' | 'map_id'>;

export function groundObjects(items: readonly WorldObject[], mapId: string) {
  return items.filter(o => !o.holder_id && (o.map_id == null || o.map_id === mapId)
    && o.tile_x != null && o.tile_y != null);
}

export function objectTile(grid: Grid, wx: number, wy: number) {
  const x = Math.floor(wx / grid.tile_size_px);
  const y = Math.floor(wy / grid.tile_size_px);
  return x >= 0 && y >= 0 && x < grid.width_tiles && y < grid.height_tiles ? { x, y } : null;
}

/** Owns one graphics layer. The host owns the camera and drag threshold. */
export class ObjectRenderer {
  private graphics?: Phaser.GameObjects.Graphics;
  private previous?: readonly WorldObject[];
  private grid?: Grid;
  private items: WorldObject[] = [];

  sync(info: Grid | null, objects: readonly WorldObject[] | undefined,
       create: () => Phaser.GameObjects.Graphics) {
    if (this.grid === info && this.previous === objects) return;
    if (!info || !objects?.length) {
      if (this.items.length) {
        this.graphics?.clear();
        this.items = [];
      }
      this.previous = objects;
      this.grid = info ?? undefined;
      return;
    }
    this.grid = info;
    this.previous = objects;
    this.items = groundObjects(objects, info.map_id);
    const g = this.graphics ??= create();
    g.clear();
    const size = info.tile_size_px;
    for (const obj of this.items) {
      if (obj.tile_x == null || obj.tile_y == null) continue;
      const x = (obj.tile_x + 0.5) * size;
      const y = (obj.tile_y + 0.5) * size;
      const u = Math.max(1, Math.floor(size / 16));
      const color = obj.hidden ? 0xc4a5ff : obj.portable ? 0xffc255 : 0x6ce3c6;
      // A parcel or a sign, with a dark outline at low zoom.
      g.fillStyle(0x213646, 0.9).fillEllipse(x, y + 5*u, 14*u, 4*u);
      g.fillStyle(0x213646).fillRect(x - 6*u, y - 6*u, 12*u, 10*u);
      g.fillStyle(color).fillRect(x - 5*u, y - 5*u, 10*u, 8*u);
      g.fillStyle(0xfff7d3).fillRect(x - 5*u, y - 5*u, 10*u, u);
      g.fillStyle(0x364958).fillRect(x - 5*u, y - 2*u, 10*u, u);
      if (obj.portable) g.fillRect(x - u, y - 5*u, 2*u, 8*u);
      else g.fillRect(x - u, y + 3*u, 2*u, 3*u);
    }
  }

  hit(wx: number, wy: number, picking = false) {
    if (!this.grid) return null;
    const tile = objectTile(this.grid, wx, wy);
    if (!tile || (!picking && !this.items.some(o => o.tile_x === tile.x && o.tile_y === tile.y))) return null;
    return tile;
  }

  reset() {
    // Scene shutdown destroys the graphics display list.
    this.graphics = undefined;
    this.grid = undefined;
    this.previous = undefined;
    this.items = [];
  }
}
