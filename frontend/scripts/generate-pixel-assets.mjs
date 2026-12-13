/**
 * Deterministic zero-dependency pixel PNG generator for Stage 2 campus-grid-v1.
 *
 * Outputs (100% project-original pixel assets, easy to replace later):
 *   - frontend/public/maps/campus-grid-v1/tileset.png   (256x32: 8 tiles x 32x32)
 *   - frontend/public/sprites/{default,student-1..student-25}.png (96x128: 3x4 frames of 32x32)
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import zlib from 'node:zlib';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const FRONTEND_ROOT = path.resolve(__dirname, '..');
const TILESET_PATH = path.join(FRONTEND_ROOT, 'public', 'maps', 'campus-grid-v1', 'tileset.png');
const SPRITES_DIR = path.join(FRONTEND_ROOT, 'public', 'sprites');

// --- Minimal deterministic RGBA PNG encoder (zero external deps) ---

const CRC_TABLE = new Uint32Array(256);
for (let n = 0; n < 256; n += 1) {
  let c = n;
  for (let k = 0; k < 8; k += 1) {
    c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
  }
  CRC_TABLE[n] = c >>> 0;
}

function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i += 1) {
    c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  }
  return (c ^ 0xffffffff) >>> 0;
}

function pngChunk(type, data) {
  const typeBuf = Buffer.from(type, 'ascii');
  const lenBuf = Buffer.alloc(4);
  lenBuf.writeUInt32BE(data.length, 0);
  const crcInput = Buffer.concat([typeBuf, data]);
  const crcBuf = Buffer.alloc(4);
  crcBuf.writeUInt32BE(crc32(crcInput), 0);
  return Buffer.concat([lenBuf, typeBuf, data, crcBuf]);
}

function encodePng(width, height, rgba) {
  const signature = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 6; // RGBA
  ihdr[10] = 0; // deflate
  ihdr[11] = 0; // filter
  ihdr[12] = 0; // non-interlaced

  const stride = width * 4;
  const raw = Buffer.alloc((stride + 1) * height);
  for (let y = 0; y < height; y += 1) {
    const rowStart = y * (stride + 1);
    raw[rowStart] = 0; // filter type 0
    rgba.copy(raw, rowStart + 1, y * stride, (y + 1) * stride);
  }
  const idat = zlib.deflateSync(raw, { level: 9 });
  return Buffer.concat([
    signature,
    pngChunk('IHDR', ihdr),
    pngChunk('IDAT', idat),
    pngChunk('IEND', Buffer.alloc(0)),
  ]);
}

class PixelCanvas {
  constructor(width, height) {
    this.width = width;
    this.height = height;
    this.data = Buffer.alloc(width * height * 4);
  }

  setPixel(x, y, hexOrRgba) {
    if (x < 0 || y < 0 || x >= this.width || y >= this.height) return;
    const [r, g, b, a = 255] = typeof hexOrRgba === 'string' ? parseHex(hexOrRgba) : hexOrRgba;
    const idx = (y * this.width + x) * 4;
    if (a === 255) {
      this.data[idx] = r;
      this.data[idx + 1] = g;
      this.data[idx + 2] = b;
      this.data[idx + 3] = 255;
      return;
    }
    if (a === 0) return;
    const srcA = a / 255;
    const dstA = this.data[idx + 3] / 255;
    const outA = srcA + dstA * (1 - srcA);
    if (outA <= 0) return;
    this.data[idx] = Math.round((r * srcA + this.data[idx] * dstA * (1 - srcA)) / outA);
    this.data[idx + 1] = Math.round((g * srcA + this.data[idx + 1] * dstA * (1 - srcA)) / outA);
    this.data[idx + 2] = Math.round((b * srcA + this.data[idx + 2] * dstA * (1 - srcA)) / outA);
    this.data[idx + 3] = Math.round(outA * 255);
  }

  fillRect(x, y, w, h, color) {
    for (let dy = 0; dy < h; dy += 1) {
      for (let dx = 0; dx < w; dx += 1) {
        this.setPixel(x + dx, y + dy, color);
      }
    }
  }

  strokeRect(x, y, w, h, color) {
    for (let dx = 0; dx < w; dx += 1) {
      this.setPixel(x + dx, y, color);
      this.setPixel(x + dx, y + h - 1, color);
    }
    for (let dy = 0; dy < h; dy += 1) {
      this.setPixel(x, y + dy, color);
      this.setPixel(x + w - 1, y + dy, color);
    }
  }

  toPngBuffer() {
    return encodePng(this.width, this.height, this.data);
  }
}

function parseHex(hex) {
  const clean = hex.replace('#', '');
  const r = Number.parseInt(clean.slice(0, 2), 16);
  const g = Number.parseInt(clean.slice(2, 4), 16);
  const b = Number.parseInt(clean.slice(4, 6), 16);
  const a = clean.length === 8 ? Number.parseInt(clean.slice(6, 8), 16) : 255;
  return [r, g, b, a];
}

// --- 1. Campus Tileset (256x32: 8 tiles x 32x32) ---

function buildTilesetPng() {
  const canvas = new PixelCanvas(256, 32);

  // Tile 0 (GID 1): Grass
  {
    const ox = 0;
    canvas.fillRect(ox, 0, 32, 32, '#86ba6d');
    for (let y = 0; y < 32; y += 2) {
      for (let x = 0; x < 32; x += 2) {
        if ((x * 7 + y * 13) % 19 === 0) canvas.fillRect(ox + x, y, 2, 2, '#79ae60');
        else if ((x * 11 + y * 5) % 23 === 0) canvas.fillRect(ox + x, y, 2, 2, '#96c97c');
      }
    }
    // Crisp little grass blade tufts
    for (const [tx, ty] of [[5, 8], [20, 6], [12, 21], [26, 24]]) {
      canvas.setPixel(ox + tx, ty, '#5f944a');
      canvas.setPixel(ox + tx + 1, ty + 1, '#5f944a');
      canvas.setPixel(ox + tx + 2, ty, '#6da356');
      canvas.setPixel(ox + tx + 1, ty + 2, '#a3d489');
    }
    // Subtle tiny blossom speck
    canvas.fillRect(ox + 23, 14, 2, 2, '#f5ecc6');
  }

  // Tile 1 (GID 2): Stone Path
  {
    const ox = 32;
    canvas.fillRect(ox, 0, 32, 32, '#dcd2bc');
    // Paver grid
    for (let y = 0; y < 32; y += 16) {
      canvas.fillRect(ox, y, 32, 1, '#bfb39a');
      canvas.fillRect(ox, y + 1, 32, 1, '#eae2d0');
    }
    // Staggered vertical stone joints
    canvas.fillRect(ox + 15, 0, 1, 16, '#bfb39a');
    canvas.fillRect(ox + 16, 1, 1, 15, '#eae2d0');
    canvas.fillRect(ox + 7, 16, 1, 16, '#bfb39a');
    canvas.fillRect(ox + 8, 17, 1, 15, '#eae2d0');
    canvas.fillRect(ox + 23, 16, 1, 16, '#bfb39a');
    canvas.fillRect(ox + 24, 17, 1, 15, '#eae2d0');
    // Warm texture pebbles
    for (const [px, py, c] of [[4, 5, '#cfc4ad'], [11, 10, '#e8e0cf'], [25, 7, '#cfc4ad'], [18, 22, '#cfc4ad'], [3, 26, '#e8e0cf']]) {
      canvas.fillRect(ox + px, py, 2, 2, c);
    }
  }

  // Tile 2 (GID 3): Wood Floor
  {
    const ox = 64;
    const plankColors = ['#cfa272', '#c79968', '#d3a878', '#c39463'];
    for (let i = 0; i < 4; i += 1) {
      const y = i * 8;
      canvas.fillRect(ox, y, 32, 8, plankColors[i]);
      canvas.fillRect(ox, y, 32, 1, '#a97d51');
      canvas.fillRect(ox, y + 1, 32, 1, '#dcba92');
      const jointX = (i % 2 === 0) ? 12 : 24;
      canvas.fillRect(ox + jointX, y, 1, 8, '#a97d51');
      // Subtle wood grain dots
      canvas.fillRect(ox + ((jointX + 7) % 28), y + 4, 3, 1, '#ba8c5d');
    }
  }

  // Tile 3 (GID 4): Stone Tile Floor (Cafeteria & Cafe)
  {
    const ox = 96;
    for (let gy = 0; gy < 2; gy += 1) {
      for (let gx = 0; gx < 2; gx += 1) {
        const light = (gx + gy) % 2 === 0;
        canvas.fillRect(ox + gx * 16, gy * 16, 16, 16, light ? '#e1e7e1' : '#d2dbd4');
        canvas.fillRect(ox + gx * 16, gy * 16, 16, 1, '#b8c3bb');
        canvas.fillRect(ox + gx * 16, gy * 16, 1, 16, '#b8c3bb');
        canvas.fillRect(ox + gx * 16 + 1, gy * 16 + 1, 14, 1, light ? '#eef3ee' : '#dfe7e1');
      }
    }
  }

  // Tile 4 (GID 5): Water
  {
    const ox = 128;
    canvas.fillRect(ox, 0, 32, 32, '#53a5c7');
    canvas.strokeRect(ox, 0, 32, 32, '#438fae');
    // Pixel water ripples
    for (const [rx, ry, rw] of [[4, 6, 8], [18, 10, 9], [6, 17, 10], [20, 23, 7], [9, 26, 8]]) {
      canvas.fillRect(ox + rx, ry, rw, 2, '#86cde6');
      canvas.fillRect(ox + rx + 1, ry + 2, rw - 2, 1, '#3f87a6');
    }
  }

  // Tile 5 (GID 6): Architectural 2.5D Wall
  {
    const ox = 160;
    // Upper cap (roof/top thickness)
    canvas.fillRect(ox, 0, 32, 14, '#244750');
    canvas.fillRect(ox, 0, 32, 2, '#3c6873');
    canvas.fillRect(ox, 12, 32, 2, '#1a343b');
    // Front facade (brick masonry)
    canvas.fillRect(ox, 14, 32, 18, '#4a6a72');
    canvas.fillRect(ox, 14, 32, 1, '#648891');
    // Brick courses
    canvas.fillRect(ox, 20, 32, 1, '#365259');
    canvas.fillRect(ox, 26, 32, 1, '#365259');
    canvas.fillRect(ox + 8, 14, 1, 6, '#365259');
    canvas.fillRect(ox + 24, 14, 1, 6, '#365259');
    canvas.fillRect(ox + 16, 20, 1, 6, '#365259');
    canvas.fillRect(ox + 6, 26, 1, 6, '#365259');
    canvas.fillRect(ox + 22, 26, 1, 6, '#365259');
    // Base grounding shadow
    canvas.fillRect(ox, 30, 32, 2, '#1e363c');
  }

  // Tile 6 (GID 7): Furniture (Desk / Bookshelf with transparent outer padding)
  {
    const ox = 192;
    // Soft floor drop shadow
    canvas.fillRect(ox + 4, 25, 24, 4, [20, 34, 38, 95]);
    // Outer wooden outline
    canvas.fillRect(ox + 3, 4, 26, 22, '#3d2817');
    // Top surface
    canvas.fillRect(ox + 5, 6, 22, 12, '#a87041');
    canvas.fillRect(ox + 5, 6, 22, 2, '#c48b5a');
    // Front panel / drawers
    canvas.fillRect(ox + 5, 18, 22, 6, '#7c4e28');
    canvas.fillRect(ox + 15, 18, 2, 6, '#4d3018');
    canvas.fillRect(ox + 9, 20, 3, 2, '#d8b67c');
    canvas.fillRect(ox + 20, 20, 3, 2, '#d8b67c');
    // Books & notebook props on desk
    canvas.fillRect(ox + 7, 8, 5, 7, '#4f829c');
    canvas.fillRect(ox + 8, 9, 3, 5, '#6ca4bf');
    canvas.fillRect(ox + 13, 9, 4, 6, '#c75a4b');
    canvas.fillRect(ox + 19, 8, 6, 7, '#f3ebd8');
    canvas.fillRect(ox + 20, 10, 4, 1, '#9ca8a4');
    canvas.fillRect(ox + 20, 12, 4, 1, '#9ca8a4');
  }

  // Tile 7 (GID 8): Collision debug marker (hidden by default)
  {
    const ox = 224;
    canvas.fillRect(ox + 2, 2, 28, 28, [215, 62, 62, 75]);
    canvas.strokeRect(ox + 2, 2, 28, 28, [215, 62, 62, 150]);
  }

  return canvas.toPngBuffer();
}

// --- 2. Character 4-Direction Walk Spritesheets (96x128: 3 cols x 4 rows of 32x32) ---

const SPRITE_PALETTES = {
  default: {
    hair: '#3b4252', hairHi: '#556075', skin: '#f6d1b3', skinShade: '#dfa985',
    coat: '#4d7f74', coatShade: '#365f56', accent: '#e8c47a', pants: '#344955', shoe: '#222b32', style: 'short',
  },
  'student-1': { // 陈宇 - 深青学院风外套
    hair: '#2b2d42', hairHi: '#45496b', skin: '#f5cfb0', skinShade: '#dda882',
    coat: '#2a6f7b', coatShade: '#1c4f58', accent: '#f2d388', pants: '#2d3a4b', shoe: '#1f2630', style: 'short',
  },
  'student-2': { // 林夏 - 暖杏针织开衫 + 长发
    hair: '#5c3a28', hairHi: '#7d523b', skin: '#fae0c8', skinShade: '#e3b896',
    coat: '#d4745e', coatShade: '#ab5441', accent: '#fff4e0', pants: '#4a5568', shoe: '#3a2c24', style: 'long',
  },
  'student-3': { // 周宁 - 芥末黄卫衣 + 鸭舌帽
    hair: '#3a2f2a', hairHi: '#5a4a42', skin: '#f3caa6', skinShade: '#d9a377',
    coat: '#d9a441', coatShade: '#b28127', accent: '#2c5364', pants: '#32424f', shoe: '#2b2b2b', style: 'cap',
  },
  'student-4': { // 李沐 - 雾霾蓝衬衫
    hair: '#232b36', hairHi: '#3d4b5e', skin: '#f7d6bb', skinShade: '#deb08e',
    coat: '#4f7ea8', coatShade: '#375c7d', accent: '#eef4f7', pants: '#3c4856', shoe: '#242930', style: 'short',
  },
  'student-5': { // 王悦 - 豆沙粉学院风 + 马尾
    hair: '#452b3b', hairHi: '#69435a', skin: '#fbe1cc', skinShade: '#e3b899',
    coat: '#b8627d', coatShade: '#8e455c', accent: '#f9e4b7', pants: '#3f3d56', shoe: '#2e242b', style: 'ponytail',
  },
  'student-6': { // 赵航 - 橄榄绿夹克
    hair: '#2f2924', hairHi: '#4d433b', skin: '#f0c4a0', skinShade: '#d49d73',
    coat: '#5c8559', coatShade: '#41633f', accent: '#e5d4a1', pants: '#3b4248', shoe: '#262320', style: 'short',
  },
  'student-7': { // 孙可 - 薰衣草紫毛衣 + 齐肩发
    hair: '#333146', hairHi: '#514d6e', skin: '#fae0c8', skinShade: '#e0b592',
    coat: '#7a6cb0', coatShade: '#584c87', accent: '#f7ece1', pants: '#3a4152', shoe: '#292638', style: 'long',
  },
  'student-8': { // 许安 - 复古砖红棒球服
    hair: '#4a3525', hairHi: '#6b4e38', skin: '#f5cfa8', skinShade: '#dba578',
    coat: '#b85042', coatShade: '#8c372b', accent: '#f0ead6', pants: '#2f3d4c', shoe: '#24211f', style: 'cap',
  },
  'student-9': { // 海军蓝针织衫
    hair: '#1f2937', hairHi: '#374151', skin: '#f6d2b4', skinShade: '#dda782',
    coat: '#284b63', coatShade: '#1b3445', accent: '#f4e8c1', pants: '#353e4a', shoe: '#1f2329', style: 'short',
  },
  'student-10': { // 薄荷绿开衫 + 长发
    hair: '#4e3529', hairHi: '#704e3d', skin: '#fbe1cc', skinShade: '#e2b695',
    coat: '#4aa38b', coatShade: '#347866', accent: '#fff7e6', pants: '#45515e', shoe: '#2f2925', style: 'long',
  },
  'student-11': { // 焦糖棕风衣 + 马尾
    hair: '#3b241d', hairHi: '#5c3a30', skin: '#f7d5b7', skinShade: '#dea982',
    coat: '#b67243', coatShade: '#8a522c', accent: '#f6ebd5', pants: '#3b3c4a', shoe: '#2b201b', style: 'ponytail',
  },
  'student-12': { // 靛蓝工装夹克 + 鸭舌帽
    hair: '#242b38', hairHi: '#3e4a61', skin: '#f1c7a4', skinShade: '#d6a076',
    coat: '#3d5a99', coatShade: '#2b406e', accent: '#f3c669', pants: '#2c3642', shoe: '#1f242b', style: 'cap',
  },
  'student-13': { // 珊瑚橙卫衣
    hair: '#3e2d24', hairHi: '#5e4538', skin: '#f9dac0', skinShade: '#e0b08d',
    coat: '#d96b52', coatShade: '#ae4e38', accent: '#faf2dc', pants: '#36454f', shoe: '#282320', style: 'short',
  },
  'student-14': { // 灰绿风衣 + 长发
    hair: '#29303b', hairHi: '#445063', skin: '#fae0c9', skinShade: '#e0b695',
    coat: '#6c8c78', coatShade: '#4e6958', accent: '#f3e7cb', pants: '#38414c', shoe: '#25282c', style: 'long',
  },
  'student-15': { // 梅子红学院衫 + 马尾
    hair: '#342433', hairHi: '#543c52', skin: '#f7d6bc', skinShade: '#ddae8c',
    coat: '#8f4767', coatShade: '#69314a', accent: '#f7e5c3', pants: '#373b4d', shoe: '#271e26', style: 'ponytail',
  },
  'student-16': { // 暖沙色冲锋衣 + 鸭舌帽
    hair: '#3d3025', hairHi: '#5c4939', skin: '#f0c5a1', skinShade: '#d49d74',
    coat: '#c29b61', coatShade: '#967442', accent: '#284a54', pants: '#34404a', shoe: '#25211d', style: 'cap',
  },
  'student-17': { // 湖蓝衬衫
    hair: '#222c36', hairHi: '#394a5b', skin: '#f8d7bc', skinShade: '#dfaf8c',
    coat: '#3588a8', coatShade: '#25647d', accent: '#f4f8fa', pants: '#303e4d', shoe: '#1e252c', style: 'short',
  },
  'student-18': { // 奶油黄针织 + 长发
    hair: '#5a3d2b', hairHi: '#7a553e', skin: '#fbe2cd', skinShade: '#e3b896',
    coat: '#d9b85b', coatShade: '#b0913d', accent: '#3d5a5e', pants: '#49525e', shoe: '#332922', style: 'long',
  },
  'student-19': { // 松柏绿运动服 + 鸭舌帽
    hair: '#272a28', hairHi: '#424744', skin: '#f2c8a4', skinShade: '#d7a177',
    coat: '#336b58', coatShade: '#224a3c', accent: '#e8d79b', pants: '#2f3a3f', shoe: '#1f2422', style: 'cap',
  },
  'student-20': { // 藕荷紫衬衫 + 马尾
    hair: '#3a2d40', hairHi: '#594763', skin: '#fae0c8', skinShade: '#e1b592',
    coat: '#957dad', coatShade: '#6f5a85', accent: '#fbf4ea', pants: '#3d4254', shoe: '#292530', style: 'ponytail',
  },
  'student-21': { // 石墨灰西装外套
    hair: '#23262b', hairHi: '#3d424a', skin: '#f4cda9', skinShade: '#d9a47a',
    coat: '#566470', coatShade: '#3c4750', accent: '#d8b67c', pants: '#2d353d', shoe: '#1d2126', style: 'short',
  },
  'student-22': { // 晴空蓝开衫 + 长发
    hair: '#4a352a', hairHi: '#6b4e3e', skin: '#fbe1cc', skinShade: '#e2b796',
    coat: '#629ec9', coatShade: '#45789e', accent: '#fff7e8', pants: '#414d5c', shoe: '#2d2724', style: 'long',
  },
  'student-23': { // 铁锈红工装 + 鸭舌帽
    hair: '#33251e', hairHi: '#523c31', skin: '#f1c6a2', skinShade: '#d69e74',
    coat: '#a64d3d', coatShade: '#7a3529', accent: '#eeddb6', pants: '#343c44', shoe: '#241e1b', style: 'cap',
  },
  'student-24': { // 苔藓绿马甲 + 马尾
    hair: '#3d3326', hairHi: '#5e4f3b', skin: '#f8d9be', skinShade: '#dfb18d',
    coat: '#768f4c', coatShade: '#566b35', accent: '#f7efd7', pants: '#3c4246', shoe: '#28251e', style: 'ponytail',
  },
  'student-25': { // 藏青条纹毛衣
    hair: '#222533', hairHi: '#3b4059', skin: '#f5d0b0', skinShade: '#dda780',
    coat: '#3b4d7a', coatShade: '#293657', accent: '#e5a96b', pants: '#2f3644', shoe: '#1e2129', style: 'short',
  },
};

function drawCharacterFrame(canvas, ox, oy, direction, stepIndex, p) {
  const outline = '#1e272e';
  const bounce = stepIndex === 1 ? 0 : -1;
  const stride = stepIndex === 0 ? -1 : stepIndex === 2 ? 1 : 0;

  // Ground shadow (stable, no bounce)
  canvas.fillRect(ox + 10, oy + 27, 12, 3, [20, 34, 38, 75]);
  canvas.fillRect(ox + 9, oy + 28, 14, 1, [20, 34, 38, 55]);

  const y0 = oy + bounce;

  // --- Legs & shoes ---
  if (direction === 'down' || direction === 'up') {
    const leftLegY = y0 + 22 + (stride === -1 ? -1 : 0);
    const rightLegY = y0 + 22 + (stride === 1 ? -1 : 0);
    // Left leg
    canvas.fillRect(ox + 11, leftLegY, 4, 5, outline);
    canvas.fillRect(ox + 12, leftLegY, 2, 3, p.pants);
    canvas.fillRect(ox + 11, leftLegY + 3, 4, 2, p.shoe);
    // Right leg
    canvas.fillRect(ox + 17, rightLegY, 4, 5, outline);
    canvas.fillRect(ox + 18, rightLegY, 2, 3, p.pants);
    canvas.fillRect(ox + 17, rightLegY + 3, 4, 2, p.shoe);
  } else {
    // Side view walking stride
    const frontShift = stride * 2;
    const backShift = -stride * 2;
    // Back leg
    canvas.fillRect(ox + 14 + backShift, y0 + 22, 4, 5, outline);
    canvas.fillRect(ox + 15 + backShift, y0 + 22, 2, 3, p.pants);
    canvas.fillRect(ox + 14 + backShift, y0 + 25, 4, 2, p.shoe);
    // Front leg
    canvas.fillRect(ox + 14 + frontShift, y0 + 22, 4, 5, outline);
    canvas.fillRect(ox + 15 + frontShift, y0 + 22, 2, 3, p.pants);
    canvas.fillRect(ox + 14 + frontShift, y0 + 25, 4, 2, p.shoe);
  }

  // --- Torso & Coat ---
  if (direction === 'down' || direction === 'up') {
    canvas.fillRect(ox + 9, y0 + 14, 14, 9, outline);
    canvas.fillRect(ox + 10, y0 + 15, 12, 7, p.coat);
    canvas.fillRect(ox + 10, y0 + 20, 12, 2, p.coatShade);
    if (direction === 'down') {
      // Shirt collar / tie / scarf accent
      canvas.fillRect(ox + 14, y0 + 15, 4, 3, p.accent);
      canvas.fillRect(ox + 15, y0 + 18, 2, 2, p.accent);
    } else {
      // Backpack / collar back accent
      canvas.fillRect(ox + 12, y0 + 16, 8, 5, p.coatShade);
      canvas.fillRect(ox + 13, y0 + 17, 6, 3, p.accent);
    }
    // Arms swinging slightly
    const leftArmY = y0 + 15 + (stride === 1 ? -1 : stride === -1 ? 1 : 0);
    const rightArmY = y0 + 15 + (stride === -1 ? -1 : stride === 1 ? 1 : 0);
    canvas.fillRect(ox + 8, leftArmY, 2, 6, outline);
    canvas.fillRect(ox + 9, leftArmY + 1, 1, 3, p.coat);
    canvas.fillRect(ox + 9, leftArmY + 4, 1, 1, p.skin);
    canvas.fillRect(ox + 22, rightArmY, 2, 6, outline);
    canvas.fillRect(ox + 22, rightArmY + 1, 1, 3, p.coat);
    canvas.fillRect(ox + 22, rightArmY + 4, 1, 1, p.skin);
  } else {
    canvas.fillRect(ox + 11, y0 + 14, 10, 9, outline);
    canvas.fillRect(ox + 12, y0 + 15, 8, 7, p.coat);
    canvas.fillRect(ox + 12, y0 + 20, 8, 2, p.coatShade);
    const accentX = direction === 'right' ? ox + 17 : ox + 13;
    canvas.fillRect(accentX, y0 + 15, 2, 4, p.accent);
    // Side arm swinging opposite to front leg
    const armX = ox + 14 - stride * 2;
    canvas.fillRect(armX, y0 + 16, 4, 5, outline);
    canvas.fillRect(armX + 1, y0 + 17, 2, 2, p.coat);
    canvas.fillRect(armX + 1, y0 + 19, 2, 1, p.skin);
  }

  // --- Head ---
  canvas.fillRect(ox + 9, y0 + 3, 14, 12, outline);
  canvas.fillRect(ox + 10, y0 + 4, 12, 10, p.skin);
  canvas.fillRect(ox + 10, y0 + 12, 12, 2, p.skinShade);

  // --- Hair & Face by direction ---
  if (direction === 'down') {
    // Hair crown + bangs
    canvas.fillRect(ox + 9, y0 + 3, 14, 5, p.hair);
    canvas.fillRect(ox + 10, y0 + 4, 10, 2, p.hairHi);
    canvas.fillRect(ox + 9, y0 + 7, 2, 4, p.hair);
    canvas.fillRect(ox + 21, y0 + 7, 2, 4, p.hair);
    if (p.style === 'long') {
      canvas.fillRect(ox + 8, y0 + 8, 2, 8, p.hair);
      canvas.fillRect(ox + 22, y0 + 8, 2, 8, p.hair);
    } else if (p.style === 'cap') {
      canvas.fillRect(ox + 9, y0 + 3, 14, 4, p.coat);
      canvas.fillRect(ox + 10, y0 + 6, 12, 2, p.accent);
    }
    // Crisp eyes
    canvas.fillRect(ox + 12, y0 + 9, 2, 2, '#1e272e');
    canvas.fillRect(ox + 18, y0 + 9, 2, 2, '#1e272e');
    // Subtle cheek blush
    canvas.setPixel(ox + 11, y0 + 11, '#eb9f9f');
    canvas.setPixel(ox + 20, y0 + 11, '#eb9f9f');
  } else if (direction === 'up') {
    // Back of hair covers head
    canvas.fillRect(ox + 10, y0 + 4, 12, 10, p.hair);
    canvas.fillRect(ox + 11, y0 + 5, 10, 3, p.hairHi);
    if (p.style === 'long') {
      canvas.fillRect(ox + 9, y0 + 10, 14, 7, p.hair);
    } else if (p.style === 'ponytail') {
      canvas.fillRect(ox + 14, y0 + 11, 4, 6, p.hair);
      canvas.fillRect(ox + 14, y0 + 10, 4, 2, p.accent);
    } else if (p.style === 'cap') {
      canvas.fillRect(ox + 10, y0 + 4, 12, 5, p.coat);
      canvas.fillRect(ox + 13, y0 + 8, 6, 2, p.accent);
    }
  } else if (direction === 'left') {
    canvas.fillRect(ox + 10, y0 + 4, 12, 4, p.hair);
    canvas.fillRect(ox + 11, y0 + 4, 9, 2, p.hairHi);
    canvas.fillRect(ox + 17, y0 + 7, 5, 7, p.hair);
    if (p.style === 'long') {
      canvas.fillRect(ox + 18, y0 + 10, 4, 7, p.hair);
    } else if (p.style === 'ponytail') {
      canvas.fillRect(ox + 21, y0 + 8, 3, 6, p.hair);
    } else if (p.style === 'cap') {
      canvas.fillRect(ox + 8, y0 + 5, 14, 2, p.coat);
      canvas.fillRect(ox + 10, y0 + 3, 12, 3, p.coat);
    }
    // Left-facing eye
    canvas.fillRect(ox + 12, y0 + 9, 2, 2, '#1e272e');
  } else {
    // direction === 'right'
    canvas.fillRect(ox + 10, y0 + 4, 12, 4, p.hair);
    canvas.fillRect(ox + 12, y0 + 4, 9, 2, p.hairHi);
    canvas.fillRect(ox + 10, y0 + 7, 5, 7, p.hair);
    if (p.style === 'long') {
      canvas.fillRect(ox + 10, y0 + 10, 4, 7, p.hair);
    } else if (p.style === 'ponytail') {
      canvas.fillRect(ox + 8, y0 + 8, 3, 6, p.hair);
    } else if (p.style === 'cap') {
      canvas.fillRect(ox + 10, y0 + 5, 14, 2, p.coat);
      canvas.fillRect(ox + 10, y0 + 3, 12, 3, p.coat);
    }
    // Right-facing eye
    canvas.fillRect(ox + 18, y0 + 9, 2, 2, '#1e272e');
  }
}

function buildSpritesheetPng(palette) {
  const canvas = new PixelCanvas(96, 128);
  const rows = ['down', 'left', 'right', 'up'];
  for (let row = 0; row < rows.length; row += 1) {
    for (let col = 0; col < 3; col += 1) {
      drawCharacterFrame(canvas, col * 32, row * 32, rows[row], col, palette);
    }
  }
  return canvas.toPngBuffer();
}

function main() {
  fs.mkdirSync(path.dirname(TILESET_PATH), { recursive: true });
  fs.mkdirSync(SPRITES_DIR, { recursive: true });

  const tilesetBuf = buildTilesetPng();
  fs.writeFileSync(TILESET_PATH, tilesetBuf);

  const keys = Object.keys(SPRITE_PALETTES);
  for (const key of keys) {
    const buf = buildSpritesheetPng(SPRITE_PALETTES[key]);
    fs.writeFileSync(path.join(SPRITES_DIR, `${key}.png`), buf);
  }
  console.log(`Generated tileset (${tilesetBuf.length} B) and ${keys.length} spritesheets.`);
}

main();
