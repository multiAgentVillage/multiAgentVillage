import type { MapPublicView } from '../../../api/maps.ts';
import type { TiledMapData } from './asset-registry.ts';
import { campusLayers } from './campus-layout.ts';

// A static painting pass over the project's original Tiled layers. There is no
// separate geometry, collision model or routing graph on the client.
export function drawCampusFloor(
  ctx: CanvasRenderingContext2D, sheet: HTMLImageElement, raw: TiledMapData, info: MapPublicView,
  layers: ReturnType<typeof campusLayers>,
) {
  const { width: w, height: h, tilewidth } = raw;
  const { ground, walls, furniture, collision } = layers;
  const size = 16;
  ctx.imageSmoothingEnabled = false;
  ctx.scale(tilewidth / size, tilewidth / size);
  const rect = (x: number, y: number, width: number, height: number, color: string) => {
    ctx.fillStyle = color;
    ctx.fillRect(x, y, width, height);
  };
  function panel(x: number, y: number, width: number, height: number, rim: string, color: string) {
    rect(x, y, width, height, rim);
    rect(x + 1, y + 1, width - 2, height - 2, color);
  }
  const indoor = (i: number) => !walls[i] && (ground[i] === 3 || ground[i] === 4);
  const index = (x: number, y: number) => y * w + x;
  // GIDs 1..5 are lawn, path, wood, stone, water in the original tileset.
  for (let i = 0; i < ground.length; i++) {
    const x = (i % w) * size;
    const y = Math.floor(i / w) * size;
    const gid = ground[i];
    ctx.drawImage(sheet, (gid - 1) * tilewidth, 0, tilewidth, tilewidth, x, y, size, size);
    if (walls[i]) continue;
    const seed = (i * 877 + (i % 13) * 397) % 1009;
    if (gid === 1) {
      rect(x, y, 16, 16, '#87c3614a');
      if (seed % 3 === 0) {
        const u = x + 2 + seed % 10;
        const v = y + 3 + seed % 9;
        rect(u, v, 4, 2, '#65954b');
        rect(u, v - 2, 1, 3, '#daef8a');
        rect(u + 3, v - 1, 1, 2, '#bcdf70');
        if (seed % 2 === 0) rect(u + 1, v - 2, 2, 2, seed % 4 ? '#fff3a9' : '#ffa685');
      }
    }
    if (gid === 2) {
      const a = Math.floor(i / w);
      rect(x, y, 16, 16, '#ffeecb42');
      if (i % w === 1 || ground[i - 1] === 1) rect(x, y, 2, 16, '#ac9e7b');
      if (ground[i - w] === 1) rect(x, y, 16, 2, '#bcae8a');
      if (ground[i + 1] === 1) rect(x + 14, y, 2, 16, '#b4a482');
      if (ground[i + w] === 1) rect(x, y + 14, 16, 2, '#b4a482');
      if ((a + i) % 7 === 0) rect(x + 4, y + 7, 5, 1, '#fff4d7');
      if (indoor(i - w) || indoor(i + w)) {
        rect(x, y + 1, 16, 13, '#aa7956');
        for (let k = 2; k < 14; k += 3) rect(x, y + k, 16, 2, '#f1ca8d');
      }
    }
    if (gid === 5) {
      rect(x, y, 16, 16, '#399ec973');
      rect(x + seed % 9, y + 4 + seed % 7, 5, 1, '#92e4e4');
      if (ground[i - w] !== gid) rect(x, y, 16, 2, '#507b73');
      if (ground[i + w] !== gid) rect(x, y + 14, 16, 2, '#e6d39e');
      if (ground[i - 1] !== gid) rect(x, y, 2, 16, '#d5bb87');
      if (ground[i + 1] !== gid) rect(x + 14, y, 2, 16, '#ebd797');
      if (ground[i - w] === gid && seed % 3 === 0) {
        rect(x + 2, y + 4, 10, 5, '#44896c');
        rect(x + 3, y + 3, 8, 4, '#70b669');
        rect(x + 6, y + 2, 3, 3, '#ffc2b1');
      }
      if (ground[i - w] === 2 && ground[i + w] === 2 && ground[i + 1] === 5) {
        for (let k = 0; k < 4; k++) rect(x + 9 + k * 2, y + 9 - k, 14 - 4 * k, 2, '#c8f4ed');
      }
    }
    if (indoor(i)) {
      if (walls[i - w]) rect(x, y, size, 4, '#35233438');
      if (walls[i - 1]) rect(x, y, 3, size, '#35233422');
      if (walls[i + 1]) rect(x + 15, y, 1, size, '#ffffcf40');
    }
  }

  const colors = ['#7f5260', '#176c72', '#b86743', '#446585', '#926633'];
  const tints = ['#e58767', '#65b6a6', '#f2bb6c', '#7aaac4', '#d99564'];
  for (let row = 0; row < h; row++) for (let col = 0; col < w; col++) {
    const i = index(col, row);
    const x = col * size;
    const y = row * size;
    if (walls[i]) {
      if (col === 0 || row === 0 || col === w - 1 || row === h - 1) {
        // Hedges stay entirely on the impassable perimeter.
        rect(x, y, 16, 16, '#23574c');
        for (let k = 0; k < 2; k++) {
          const u = x + 8 * k;
          const v = y + (i * 13 + k * 7) % 4;
          rect(u, v + 3, 8, 8, '#357651');
          rect(u + 1, v + 1, 6, 8, '#4e9855');
          rect(u + 2, v, 4, 5, i % 3 ? '#89b957' : '#a2ca64');
          rect(u + 1, v + 2, 3, 2, '#b2d578');
        }
        continue;
      }
      const band = (row < h / 2 ? (col < w * .37 ? 0 : col < w * .72 ? 1 : 2) : (col < w / 2 ? 3 : 4));
      const horizontal = walls[i - 1] || walls[i + 1];
      rect(x, y, 16, 16, '#2a4549');
      if (horizontal) {
        rect(x, y + 1, 16, 10, colors[band]);
        rect(x, y + 1, 16, 5, tints[band]);
        rect(x, y + 2, 16, 1, '#ffe8ae');
        rect(x, y + 12, 16, 2, '#496066');
        if (indoor(i + w) && col % 4 < 2 && walls[i - 1] && walls[i + 1]) {
          panel(x, y + 4, 16, 10, '#33484d', '#90ccd0');
          rect(x + 1, y + 5, 14, 2, '#e2f5df');
          rect(x + 7, y + 5, 2, 8, '#4a666b');
        }
        if (!walls[i - 1]) rect(x, y, 2, size, '#f7d589');
        if (!walls[i + 1]) rect(x + 14, y, 2, size, '#f7d589');
      } else {
        rect(x + 2, y, 12, size, '#496166');
        rect(x + 3, y, 3, size, tints[band]);
        rect(x + 7, y, 6, size, '#344e53');
        rect(x + 1, y + 13, 14, 2, '#253c43');
        if (!walls[i - w]) rect(x, y, 16, 2, '#ffda85');
        if (!walls[i + w]) rect(x, y + 14, 16, 2, '#ffda85');
      }
    }
    if (!furniture[i] || !collision[i]) continue;
    panel(x, y, 16, 16, '#593f36', '#926240');
    if (ground[i] === 4) {
      panel(x + 1, y + 1, 14, 11, '#e8c38b', '#ffedba');
      rect(x + 3, y + 3, 10, 7, '#607975');
      rect(x + 4, y + 4, 8, 5, i % 2 ? '#e28455' : '#9aba62');
      rect(x + 5, y + 4, 3, 2, '#ffdd81');
    } else if (col >= w / 3 && col < 2 * w / 3) {
      for (let j = 0; j < 2; j++) {
        rect(x + 1, y + 1 + j * 7, 14, 6, '#453936');
        for (let k = 0; k < 6; k++) {
          const book = ['#ce7951', '#f6d78d', '#809ba9', '#8bb48a', '#f5ead7'][(i + j * 2 + k) % 5];
          rect(x + 2 + k * 2, y + 2 + j * 7 + (k % 2), 2, 5 - (k % 2), book);
        }
      }
    } else {
      panel(x + 1, y + 1, 14, 11, '#ac703f', '#eab974');
      rect(x + 3, y + 3, 8, 6, '#fff1bb');
      rect(x + 4, y + 5, 5, 1, '#ccab80');
      rect(x + 12, y + 3, 1, 6, '#38757a');
    }
  }

  // Only flat, walkable decals under existing spots. Never draw a new blocking prop.
  for (const spot of info.spots) {
    const x = spot.tile.x * size;
    const y = spot.tile.y * size;
    const accent = ['#aa6142', '#237976', '#9b574e', '#496788', '#a36033', '#398169']
      [info.sectors.findIndex(s => s.sector_id === spot.sector_id)] ?? '#397874';
    panel(x, y + 3, 16, 11, '#714d39', '#fae2aa');
    rect(x + 2, y + 5, 12, 7, accent);
    rect(x + 5, y + 8, 6, 1, '#f8db96');
    rect(x + 7, y + 7, 2, 3, '#f8db96');
  }
}
