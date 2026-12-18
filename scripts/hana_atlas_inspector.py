"""Generate 16x16 grid-numbered contact sheets for Hana Caraka assets.

Outputs go strictly to the scratch directory so zero external art ever enters Git.
Run:
    python scripts/hana_atlas_inspector.py --out <scratch_dir>
"""
from __future__ import annotations

import argparse
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parents[1]
HANA_ROOT = REPO_ROOT / "assets_external" / "hana_caraka"


def _load_font(size: int = 11) -> ImageFont.ImageFont:
    for name in ("consola.ttf", "arial.ttf", "DejaVuSansMono.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render_grid_panel(
    rel_path: str,
    *,
    scale: int = 3,
    tile: int = 16,
    label_step: int = 1,
) -> Image.Image:
    src_path = HANA_ROOT / rel_path
    im = Image.open(src_path).convert("RGBA")
    w, h = im.size
    sw, sh = w * scale, h * scale
    header_h = 22
    pad = 8
    panel = Image.new("RGBA", (sw + pad * 2, sh + header_h + pad * 2), (28, 32, 38, 255))
    draw = ImageDraw.Draw(panel)
    font_hdr = _load_font(12)
    font_cell = _load_font(9)

    draw.text((pad, 4), f"{rel_path} ({w}x{h}, {w // tile}x{h // tile} @ {tile}px)", fill=(245, 226, 154, 255), font=font_hdr)

    # Checkerboard background so transparent pixels are unmistakable
    chk = Image.new("RGBA", (sw, sh), (44, 48, 56, 255))
    cdraw = ImageDraw.Draw(chk)
    step_px = max(8, (tile * scale) // 2)
    for y in range(0, sh, step_px):
        for x in range(0, sw, step_px):
            if ((x // step_px) + (y // step_px)) % 2 == 0:
                cdraw.rectangle([x, y, x + step_px - 1, y + step_px - 1], fill=(56, 61, 70, 255))

    scaled = im.resize((sw, sh), Image.Resampling.NEAREST)
    chk.alpha_composite(scaled)
    panel.alpha_composite(chk, (pad, header_h + pad))

    ox, oy = pad, header_h + pad
    cols = max(1, w // tile)
    rows = max(1, h // tile)
    cell_px = tile * scale
    for c in range(cols + 1):
        x = ox + c * cell_px
        draw.line([(x, oy), (x, oy + sh)], fill=(255, 110, 110, 140), width=1)
    for r in range(rows + 1):
        y = oy + r * cell_px
        draw.line([(ox, y), (ox + sw, y)], fill=(255, 110, 110, 140), width=1)

    for r in range(0, rows, label_step):
        for c in range(0, cols, label_step):
            x = ox + c * cell_px + 2
            y = oy + r * cell_px + 1
            txt = f"{c},{r}"
            draw.rectangle([x - 1, y, x + len(txt) * 5 + 1, y + 10], fill=(10, 14, 18, 165))
            draw.text((x, y), txt, fill=(140, 245, 255, 255), font=font_cell)

    return panel


def stack_panels(panels: list[Image.Image], *, max_width: int = 1900, gap: int = 14) -> Image.Image:
    rows_layout: list[list[Image.Image]] = []
    cur_row: list[Image.Image] = []
    cur_w = 0
    for p in panels:
        if cur_row and cur_w + gap + p.width > max_width:
            rows_layout.append(cur_row)
            cur_row = [p]
            cur_w = p.width
        else:
            cur_row.append(p)
            cur_w = p.width if not cur_row[:-1] else cur_w + gap + p.width
    if cur_row:
        rows_layout.append(cur_row)

    total_w = max(sum(p.width for p in row) + gap * (len(row) - 1) for row in rows_layout) + gap * 2
    row_heights = [max(p.height for p in row) for row in rows_layout]
    total_h = sum(row_heights) + gap * (len(rows_layout) + 1)
    out = Image.new("RGBA", (total_w, total_h), (18, 21, 26, 255))
    y = gap
    for row, rh in zip(rows_layout, row_heights):
        x = gap
        for p in row:
            out.alpha_composite(p, (x, y))
            x += p.width + gap
        y += rh + gap
    return out


def build_character_and_palette_sheet() -> Image.Image:
    base_dir = HANA_ROOT / "base_character"
    char_entries: list[tuple[str, Path]] = [("Base", base_dir / "Basic" / "idle.png")]
    premade = base_dir / "Premade Character"
    for d in sorted(premade.iterdir()):
        if not d.is_dir():
            continue
        idles = sorted(d.glob("*idle.png"))
        if idles:
            char_entries.append((d.name, idles[0]))

    font = _load_font(12)
    font_sm = _load_font(10)
    cell = 110
    char_panel = Image.new("RGBA", (len(char_entries) * cell + 20, 190), (28, 32, 38, 255))
    cd = ImageDraw.Draw(char_panel)
    cd.text((10, 6), "All 9 Hana Base/Premade Characters (front idle + right walk frame 2, 4x)", fill=(245, 226, 154, 255), font=font)
    for idx, (name, idle_path) in enumerate(char_entries):
        im = Image.open(idle_path).convert("RGBA")
        # row 1 = down, col 0 -> crop 24x24 around (28..52, 18..42)
        front = im.crop((28, 79 + 18, 52, 79 + 42)).resize((96, 96), Image.Resampling.NEAREST)
        x = 10 + idx * cell
        cd.rectangle([x, 32, x + 98, 130], fill=(64, 72, 82, 255), outline=(120, 140, 150, 255))
        char_panel.alpha_composite(front, (x + 1, 33))
        cd.text((x + 4, 136), name, fill=(235, 245, 240, 255), font=font)

        # Unique non-transparent color count
        colors = {(r, g, b) for r, g, b, a in front.getdata() if a > 0}
        cd.text((x + 4, 154), f"{len(colors)} colors", fill=(160, 210, 220, 255), font=font_sm)

    # Palette sheet
    pal_im = Image.open(base_dir / "Color palette" / "color palette.png").convert("RGBA")
    pw, ph = pal_im.size
    sw, sh = 74, 26
    pal_panel = Image.new("RGBA", (pw * sw + 40, ph * sh + 40), (28, 32, 38, 255))
    pd = ImageDraw.Draw(pal_panel)
    pd.text((10, 8), f"Official Character Color Palette ({pw}x{ph})", fill=(245, 226, 154, 255), font=font)
    for y in range(ph):
        pd.text((6, 32 + y * sh + 6), f"r{y:02d}", fill=(180, 195, 200, 255), font=font_sm)
        for x in range(pw):
            r, g, b, a = pal_im.getpixel((x, y))
            bx = 32 + x * sw
            by = 32 + y * sh
            if a == 0:
                pd.rectangle([bx, by, bx + sw - 4, by + sh - 4], outline=(70, 75, 85, 255))
                continue
            pd.rectangle([bx, by, bx + sw - 4, by + sh - 4], fill=(r, g, b, 255), outline=(15, 18, 22, 255))
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            txt_col = (18, 20, 24, 255) if lum > 140 else (245, 245, 245, 255)
            pd.text((bx + 4, by + 6), f"#{r:02x}{g:02x}{b:02x}", fill=txt_col, font=font_sm)

    return stack_panels([char_panel, pal_panel], max_width=1400)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    out_dir: Path = args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    sheets: dict[str, list[tuple[str, int, int]]] = {
        "01_outdoor_ground_water.png": [
            ("topdown_tileset/Version 2.0/Tileset/Spring/Spring1.png", 3, 1),
            ("topdown_tileset/Version 2.0/Tileset/Spring/Spring2.png", 3, 1),
            ("topdown_tileset/Version 2.0/Tileset/Fall/Fall1.png", 3, 1),
            ("topdown_tileset/Version 2.0/Tileset/Fall/Fall2.png", 3, 1),
            ("topdown_tileset/Props/Pavement.png", 3, 1),
            ("topdown_tileset/Version 2.0/Props/Pavement.png", 3, 1),
            ("topdown_tileset/Tileset/Water/Spring/Shallow/water - spring - shallow1.png", 3, 1),
            ("topdown_tileset/Tileset/Water/Spring/Deep/water - spring - deep1.png", 3, 1),
            ("topdown_tileset/Version 2.0/Water/Water 4/Color 1/water 4-1-1.png", 3, 1),
            ("topdown_tileset/Version 2.0/Water/Water 1/Color 1/water 1-1-1.png", 2, 1),
        ],
        "02_outdoor_props_nature.png": [
            ("topdown_tileset/Props/Tree.png", 2, 2),
            ("topdown_tileset/Version 2.0/Props/Tree.png", 3, 1),
            ("topdown_tileset/Props/Bush.png", 3, 1),
            ("topdown_tileset/Props/Flower.png", 3, 1),
            ("topdown_tileset/Props/Sign.png", 3, 1),
            ("topdown_tileset/Props/Fence/Fence - stone.png", 3, 1),
            ("topdown_tileset/Version 2.0/Props/Fence.png", 3, 1),
        ],
        "03_outdoor_bridges_pond.png": [
            ("topdown_tileset/Props/Bridge/Bridge - stone.png", 3, 1),
            ("topdown_tileset/Props/Bridge/Bridge - wood.png", 3, 1),
            ("topdown_tileset/Version 2.0/Props/Bridge.png", 2, 1),
            ("topdown_tileset/Version 2.0/Props/Water Plants.png", 3, 1),
            ("topdown_tileset/Props/Water Lily/water lily 1.png", 3, 1),
            ("topdown_tileset/Props/Water Lily/water lily 2.png", 3, 1),
            ("topdown_tileset/Props/Water Lily/water lily 3.png", 3, 1),
            ("topdown_tileset/Props/Water Lily/water lily 4.png", 3, 1),
            ("topdown_tileset/Props/Water Lily/water lily 5.png", 3, 1),
            ("topdown_tileset/Props/Water Lily/water lily 6.png", 3, 1),
            ("topdown_tileset/Props/Water Lily/water lily 7.png", 3, 1),
            ("topdown_tileset/Props/Water Lily/water lily 8.png", 3, 1),
            ("topdown_tileset/Props/Water Plants/water plant 1.png", 3, 1),
            ("topdown_tileset/Props/Water Plants/water plant 3.png", 3, 1),
            ("topdown_tileset/Props/Water Plants/water plant 5.png", 3, 1),
            ("topdown_tileset/Props/Water Plants/water plant 7.png", 3, 1),
        ],
        "04_indoor_floors_walls.png": [
            ("fantasy_interior/Floor/Floor - all.png", 2, 2),
            ("fantasy_interior/Wall/Wall - all.png", 2, 2),
            ("fantasy_interior/Props/door.png", 3, 1),
            ("fantasy_interior/Props/window.png", 3, 1),
        ],
        "05_indoor_furniture_study_dorm.png": [
            ("fantasy_interior/Props/Bed/bed.png", 2, 1),
            ("fantasy_interior/Props/shelf.png", 2, 2),
            ("fantasy_interior/Props/wardrobe.png", 3, 1),
            ("fantasy_interior/Props/Cabinet/cabinet.png", 3, 1),
            ("fantasy_interior/Props/chalkboard.png", 3, 1),
            ("fantasy_interior/Props/quest board.png", 3, 1),
            ("fantasy_interior/Props/Table/connected table.png", 3, 1),
            ("fantasy_interior/Props/Table/table - small.png", 3, 1),
            ("fantasy_interior/Props/Chair/chair.png", 3, 1),
        ],
        "06_indoor_canteen_auditorium_decor.png": [
            ("fantasy_interior/Props/Food/table + food.png", 2, 1),
            ("fantasy_interior/Props/Kitchen/kitchen props.png", 3, 1),
            ("fantasy_interior/Props/Sofa/sofa.png", 3, 1),
            ("fantasy_interior/Props/Animated/turntable.png", 2, 1),
            ("fantasy_interior/Props/Animated/Fireplace/fireplace.png", 3, 1),
            ("fantasy_interior/Props/Decor/grandfather clock.png", 3, 1),
            ("fantasy_interior/Props/Decor/painting.png", 3, 1),
            ("fantasy_interior/Props/banner.png", 3, 1),
            ("fantasy_interior/Props/Plants/plants.png", 3, 1),
            ("fantasy_interior/Props/Carpet/carpet 1.png", 3, 1),
            ("fantasy_interior/Props/Carpet/carpet 2.png", 3, 1),
            ("fantasy_interior/Props/Carpet/carpet 3.png", 3, 1),
        ],
        "07_indoor_bathroom_and_structure.png": [
            ("fantasy_interior/Props/Bathroom/bathroom props.png", 3, 1),
            ("fantasy_interior/Props/mirror.png", 3, 1),
            ("fantasy_interior/Structure/Column.png", 3, 1),
            ("fantasy_interior/Props/Table/table - big 1-1.png", 3, 1),
            ("fantasy_interior/Props/Table/table - big 2-1.png", 3, 1),
        ],
    }

    for filename, items in sheets.items():
        panels = [render_grid_panel(rel, scale=sc, label_step=step) for rel, sc, step in items]
        sheet = stack_panels(panels)
        target = out_dir / filename
        sheet.save(target)
        print(f"Wrote {target} ({sheet.size[0]}x{sheet.size[1]})")

    char_sheet = build_character_and_palette_sheet()
    char_target = out_dir / "08_characters_and_palette.png"
    char_sheet.save(char_target)
    print(f"Wrote {char_target} ({char_sheet.size[0]}x{char_sheet.size[1]})")


if __name__ == "__main__":
    main()
