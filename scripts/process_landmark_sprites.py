"""Chroma-key & pixel-grid processor for the 3 user-generated Tsinghua landmarks (v7).

Processes the three 2048x2048 Gemini-generated 2.5D Tsinghua landmark images:
  1. Second Gate   (Gemini_Generated_Image_c416a77bbb52c6a0.jpeg) -> 320x192 (10x6 tiles, base + walk-under lintel)
  2. Grand Audit.  (Gemini_Generated_Image_c42033d8302407a7.jpeg) -> 448x256 (14x8 tiles, tile_y=0..8, 0px overlap w/ hall!)
  3. Lotus Pavil.  (Gemini_Generated_Image_9c8947e3fb026614.jpeg) -> 224x192 (7x6 tiles, base + walk-under roof)

Applies exact native pixel-block core sampling (eliminating JPEG edge ringing),
chroma-key removal of #FF00FF magenta (including inner arches & carved railing cutouts),
1px magenta de-fringe edge cleanup, and crisp grounded cast shadows.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = REPO_ROOT / "frontend" / "public" / "maps" / "tsinghua-grid-v1" / "landmarks"
SRC_SECOND_GATE = "Gemini_Generated_Image_c416a77bbb52c6a0.jpeg"
SRC_AUDITORIUM = "Gemini_Generated_Image_c42033d8302407a7.jpeg"
SRC_LOTUS_PAVILION = "Gemini_Generated_Image_9c8947e3fb026614.jpeg"

INK = (47, 59, 61, 255)
SHADOW_WARM = (48, 42, 40, 82)
SHADOW_SOFT = (48, 42, 40, 42)


def alpha_rect(target: Image.Image, x0: int, y0: int, x1: int, y1: int, rgba: tuple[int, int, int, int]) -> None:
    ov = Image.new("RGBA", target.size, (0, 0, 0, 0))
    ImageDraw.Draw(ov).rectangle([x0, y0, x1, y1], fill=rgba)
    target.alpha_composite(ov)


def alpha_poly(target: Image.Image, pts: list[tuple[int, int]], rgba: tuple[int, int, int, int]) -> None:
    ov = Image.new("RGBA", target.size, (0, 0, 0, 0))
    ImageDraw.Draw(ov).polygon(pts, fill=rgba)
    target.alpha_composite(ov)


def sample_native_grid_and_key(path: Path, cell: int) -> Image.Image:
    """Sample inner-core pixels on an exact `cell x cell` native pixel grid, key #FF00FF, and de-fringe cleanly."""
    raw = Image.open(path).convert("RGBA")
    rw, rh = raw.size
    gw, gh = rw // cell, rh // cell
    px_s = raw.load()

    # Sample inner 50% core of each pixel block to avoid JPEG edge artifacts completely!
    pad0 = max(1, cell // 4)
    pad1 = max(pad0 + 1, cell - pad0)
    count = (pad1 - pad0) ** 2

    grid = Image.new("RGBA", (gw, gh), (0, 0, 0, 0))
    px_d = grid.load()
    for gy in range(gh):
        by = gy * cell
        for gx in range(gw):
            bx = gx * cell
            rs = gs = bs = 0
            for dy in range(pad0, pad1):
                for dx in range(pad0, pad1):
                    r, g, b, _ = px_s[bx + dx, by + dy]
                    rs += r
                    gs += g
                    bs += b
            r, g, b = rs // count, gs // count, bs // count
            # Chroma-key #FF00FF magenta (including inner arches & carved railing lattice holes!)
            magenta_excess = min(r, b) - g
            if magenta_excess > 48 and r > 125 and b > 125:
                px_d[gx, gy] = (0, 0, 0, 0)
            else:
                px_d[gx, gy] = (r, g, b, 255)

    # 2-pass edge de-fringe: remove any residual purple/pink JPEG halo on pixels bordering transparency!
    for _ in range(2):
        snap = grid.copy()
        spx = snap.load()
        for gy in range(gh):
            for gx in range(gw):
                r, g, b, a = spx[gx, gy]
                if a == 0:
                    continue
                touches_bg = False
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        nx, ny = gx + dx, gy + dy
                        if nx < 0 or ny < 0 or nx >= gw or ny >= gh or spx[nx, ny][3] == 0:
                            touches_bg = True
                            break
                    if touches_bg:
                        break
                if not touches_bg:
                    continue
                m_ex = min(r, b) - g
                if m_ex > 42:
                    # Pure residual magenta fringe pixel -> remove cleanly!
                    px_d[gx, gy] = (0, 0, 0, 0)
                elif m_ex > 16:
                    lum = (r + g + b) // 3
                    if lum < 105:
                        # Magenta-tinted dark outline -> snap cleanly to Otterisk #2f3b3d ink!
                        px_d[gx, gy] = INK
                    else:
                        # Neutralize purple cast on light stone/wood edge pixels
                        px_d[gx, gy] = (min(r, g + 14), g, min(b, g + 10), 255)

    # Tight non-transparent crop
    bbox = grid.getbbox()
    assert bbox is not None, f"Empty keyed image for {path}"
    return grid.crop(bbox)


def build_second_gate(source: Path) -> tuple[Image.Image, Image.Image]:
    """Second Gate -> 320x192 (10x6 tiles), 1:1 native 8px-grid crisp extraction (248x178) + walk-under split!"""
    sprite = sample_native_grid_and_key(source, cell=8)  # ~248x178 exact crisp pixels (園華清 crystal sharp!)
    sw, sh = sprite.size
    # Preserve exact 1:1 native pixel sharpness (zero fractional scaling blur!) inside 320x192 (10x6 tiles)
    canvas = Image.new("RGBA", (320, 192), (0, 0, 0, 0))
    ox = (320 - sw) // 2
    oy = 192 - sh - 4  # Leave 4px at bottom for warm grounded pier cast shadow

    # Grounded cast shadow strictly under the left & right pier bases (central arch x=132..188 completely open!)
    alpha_rect(canvas, ox + 4, 184, ox + int(sw * 0.39), 189, SHADOW_WARM)
    alpha_rect(canvas, ox + int(sw * 0.61), 184, ox + sw - 4, 189, SHADOW_WARM)
    alpha_rect(canvas, ox + 8, 189, ox + int(sw * 0.37), 191, SHADOW_SOFT)
    alpha_rect(canvas, ox + int(sw * 0.63), 189, ox + sw - 8, 191, SHADOW_SOFT)
    canvas.alpha_composite(sprite, (ox, oy))

    # Clean walk-under split right at arch springline (~56% of gate height -> characters walk cleanly under 園華清 lintel!)
    split_y = oy + int(sh * 0.56)
    base_im = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    lintel_im = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    base_im.alpha_composite(canvas.crop((0, split_y, 320, 192)), (0, split_y))
    lintel_im.alpha_composite(canvas.crop((0, 0, 320, split_y)), (0, 0))
    return base_im, lintel_im


def key_fullres_and_resize(path: Path, target_w: int, target_h: int) -> Image.Image:
    """Chroma-key #FF00FF at full resolution with 2px de-fringe, premultiplied BOX downsample, and crisp alpha snap."""
    raw = Image.open(path).convert("RGBA")
    rw, rh = raw.size
    px = raw.load()

    # 1. Key #FF00FF magenta cleanly at full resolution (2648x1472) before resizing so ZERO pink blends into edges!
    for y in range(rh):
        for x in range(rw):
            r, g, b, _ = px[x, y]
            if (min(r, b) - g) > 46 and r > 120 and b > 120:
                px[x, y] = (0, 0, 0, 0)

    bbox = raw.getbbox()
    assert bbox is not None, f"Empty keyed image for {path}"
    cropped = raw.crop(bbox)
    cw, ch = cropped.size
    cpx = cropped.load()

    # 2. 2px magenta edge decontamination at full resolution
    for _ in range(2):
        snap = cropped.copy()
        spx = snap.load()
        for y in range(ch):
            for x in range(cw):
                r, g, b, a = spx[x, y]
                if a == 0:
                    continue
                if any(
                    nx < 0 or ny < 0 or nx >= cw or ny >= ch or spx[nx, ny][3] == 0
                    for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1))
                ):
                    m_ex = min(r, b) - g
                    if m_ex > 32:
                        cpx[x, y] = (0, 0, 0, 0)
                    elif m_ex > 14:
                        lum = (r + g + b) // 3
                        cpx[x, y] = INK if lum < 105 else (min(r, g + 12), g, min(b, g + 10), 255)

    # 3. Downsample cleanly with LANCZOS on alpha-aware image, then crisp pixel-art alpha snap & final 1px de-fringe!
    resized = cropped.resize((target_w, target_h), Image.Resampling.LANCZOS)
    rpx = resized.load()
    for y in range(target_h):
        for x in range(target_w):
            r, g, b, a = rpx[x, y]
            if a < 120:
                rpx[x, y] = (0, 0, 0, 0)
            else:
                m_ex = min(r, b) - g
                if m_ex > 24:
                    lum = (r + g + b) // 3
                    rpx[x, y] = INK if lum < 110 else (min(r, g + 12), g, min(b, g + 10), 255)
                else:
                    rpx[x, y] = (r, g, b, 255)
    return resized


def build_auditorium_dome(source: Path) -> Image.Image:
    """Wider Grand Auditorium -> 448x256 (14x8 tiles at tile_y=0..8 -> bottom strictly <= y=8.0, ZERO overlap!)."""
    # Exact natural aspect ratio of new wider Auditorium (1998x1325 = 1.508): 374x248 fits 448x256 with 0% distortion!
    sprite = key_fullres_and_resize(source, 374, 248)
    sw, sh = sprite.size
    canvas = Image.new("RGBA", (448, 256), (0, 0, 0, 0))
    ox = (448 - sw) // 2   # = 37 -> spans x=36.15..47.85 (dead center on x=42.0, >2 full tiles clear of flanking trees!)
    oy = 256 - sh - 4      # = 4 -> bottom steps end cleanly at y=252 (< 256 = y=8.0 -> 0px overlap with hall y=8..18!)

    # Warm grounded cast shadow under both brick side wings and protruding front marble entrance steps!
    alpha_rect(canvas, ox + 4, oy + int(sh * 0.85), ox + sw - 4, oy + int(sh * 0.91), SHADOW_WARM)
    alpha_rect(canvas, ox + int(sw * 0.35), oy + sh - 3, ox + int(sw * 0.65), oy + sh + 2, SHADOW_WARM)
    alpha_rect(canvas, ox + int(sw * 0.37), oy + sh + 2, ox + int(sw * 0.63), oy + sh + 3, SHADOW_SOFT)
    canvas.alpha_composite(sprite, (ox, oy))
    return canvas


def build_lotus_pavilion(source: Path) -> tuple[Image.Image, Image.Image]:
    """Lotus Pavilion -> 224x192 (7x6 tiles, dead center x=14.5!) with walk-under curved roof split!"""
    # Exact 16px native grid (120x121), scaled cleanly to 184x186 (exact aspect ratio, fits 7x6 island with zero overhang!)
    sprite_nat = sample_native_grid_and_key(source, cell=16)  # 120x121 exact pixel-art grid!
    # Keep 100% crisp pixel aesthetics: scale to 186x188 using NEAREST on exact grid (or 93x94 @ 2x!)
    # Checking 94x95 @ 2x = 188x190 preserves crisp chunky 2x2 Otterisk pixel parity with the surrounding 32px tiles!
    sprite_94 = sprite_nat.resize((94, 95), Image.Resampling.NEAREST)
    sprite = sprite_94.resize((188, 190), Image.Resampling.NEAREST)

    canvas = Image.new("RGBA", (224, 192), (0, 0, 0, 0))
    ox = (224 - 188) // 2  # = 18 -> dead center on x=14.5!
    oy = 0

    # Warm octagonal grounded cast shadow right under the cream limestone base
    alpha_poly(
        canvas,
        [(ox + 28, 174), (ox + 68, 191), (ox + 120, 191), (ox + 160, 174), (ox + 144, 158), (ox + 44, 158)],
        SHADOW_WARM,
    )
    canvas.alpha_composite(sprite, (ox, oy))

    # Clean walk-under split directly below overhanging curved eaves (rel_y = 0.615 -> y=117!)
    split_y = 117
    base_im = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    roof_im = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    base_im.alpha_composite(canvas.crop((0, split_y, 224, 192)), (0, split_y))
    roof_im.alpha_composite(canvas.crop((0, 0, 224, split_y)), (0, 0))
    return base_im, roof_im


def main() -> None:
    parser = argparse.ArgumentParser(description="Process the three original Tsinghua landmark JPEGs.")
    parser.add_argument("input_dir", type=Path, help="Directory containing the three source JPEGs")
    parser.add_argument("--preview", type=Path, help="Optional contact sheet output path")
    args = parser.parse_args()
    for name in (SRC_SECOND_GATE, SRC_AUDITORIUM, SRC_LOTUS_PAVILION):
        if not (args.input_dir / name).is_file():
            parser.error(f"Missing source image: {name}")
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    sg_base, sg_lintel = build_second_gate(args.input_dir / SRC_SECOND_GATE)
    sg_base.save(OUT_DIR / "second-gate-base.png")
    sg_lintel.save(OUT_DIR / "second-gate-lintel.png")

    aud = build_auditorium_dome(args.input_dir / SRC_AUDITORIUM)
    aud.save(OUT_DIR / "auditorium-dome.png")

    lp_base, lp_roof = build_lotus_pavilion(args.input_dir / SRC_LOTUS_PAVILION)
    lp_base.save(OUT_DIR / "lotus-pavilion-base.png")
    lp_roof.save(OUT_DIR / "lotus-pavilion-roof.png")

    # Side-by-side contact sheet on campus autumn plaza, green lawn, and pond water!
    sheet = Image.new("RGBA", (1120, 340), (144, 198, 134, 255))
    sd = ImageDraw.Draw(sheet)
    sd.rectangle([16, 40, 356, 300], fill=(228, 184, 118, 255))
    sd.rectangle([380, 40, 848, 300], fill=(144, 198, 134, 255))
    sd.rectangle([868, 40, 1104, 300], fill=(116, 174, 210, 255))

    sheet.alpha_composite(sg_base, (26, 72))
    sheet.alpha_composite(sg_lintel, (26, 72))
    sheet.alpha_composite(aud, (390, 42))
    sheet.alpha_composite(lp_base, (874, 72))
    sheet.alpha_composite(lp_roof, (874, 72))
    if args.preview:
        args.preview.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(args.preview)

    print("Processed all 3 user-generated Tsinghua landmarks (v7):")
    for p in sorted(OUT_DIR.glob("*.png")):
        im = Image.open(p)
        print(f"  {p.name:28s} {im.size}")



if __name__ == "__main__":
    main()
