"""Deterministic Hana Caraka external skin compiler (skin v5) and preview renderer.

Reads:
  - assets_external/hana_caraka/ (gitignored)
  - scripts/hana_tile_dict.json (connected-component verified coordinate dictionary)
  - backend/scripts/generate_tsinghua_grid_v1.py (authoritative 84x56 blueprint)
  - frontend/public/maps/tsinghua-grid-v1/landmarks/*.png (cartoonized original landmarks)

Modes:
  --preview-only --preview-dir <dir>
      Phase A visual gate: renders high-res full map preview, 4 regional 2x closeups,
      4 sample Hana characters (4x 4-dir 8-frame strips, incl. both redesigned Professors),
      and characters-on-map overlay. Does NOT touch frontend/public/skins/ or app code.
  --full
      Phase B production build: compiles complete external skin into gitignored
      frontend/public/skins/hana/ (skin.json, base.png, foreground.png, water-frames.png,
      waterfall-frames.png, and 26 lossless 8x4 40x40 character spritesheets).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parents[1]
HANA_ROOT = REPO_ROOT / "assets_external" / "hana_caraka"
DICT_PATH = REPO_ROOT / "scripts" / "hana_tile_dict.json"
LANDMARKS_DIR = REPO_ROOT / "frontend" / "public" / "maps" / "tsinghua-grid-v1" / "landmarks"
SKIN_OUT_DIR = REPO_ROOT / "frontend" / "public" / "skins" / "hana"

sys.path.insert(0, str(REPO_ROOT / "backend" / "scripts"))
import generate_tsinghua_grid_v1 as map_gen  # noqa: E402

NAT_TILE = 16
OUT_TILE = 32
WIDTH = map_gen.WIDTH_TILES
HEIGHT = map_gen.HEIGHT_TILES

_IMG_CACHE: dict[str, Image.Image] = {}


def load_hana_image(rel_path: str) -> Image.Image:
    im = _IMG_CACHE.get(rel_path)
    if im is None:
        im = Image.open(HANA_ROOT / rel_path).convert("RGBA")
        _IMG_CACHE[rel_path] = im
    return im


def crop_spec(spec: dict[str, Any]) -> Image.Image:
    im = load_hana_image(spec["file"])
    x, y, w, h = spec["rect"]
    return im.crop((x, y, x + w, y + h))


def tint_image(im: Image.Image, target_rgb: tuple[int, int, int], strength: float = 0.55) -> Image.Image:
    """Softly tint a neutral/light rug or bed sprite while keeping dark pixel outlines crisp."""
    out = im.copy()
    px = out.load()
    tr, tg, tb = target_rgb
    for y in range(out.height):
        for x in range(out.width):
            r, g, b, a = px[x, y]
            if a == 0:
                continue
            if r < 65 and g < 65 and b < 65:
                continue
            lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
            nr = int(r * (1 - strength) + min(255, tr * lum * 1.35) * strength)
            ng = int(g * (1 - strength) + min(255, tg * lum * 1.35) * strength)
            nb = int(b * (1 - strength) + min(255, tb * lum * 1.35) * strength)
            px[x, y] = (max(0, min(255, nr)), max(0, min(255, ng)), max(0, min(255, nb)), a)
    return out


# ==============================================================================
# 0. Otterisk 47-Tile Blob Autotile Engine (zero inverted seams!)
# ==============================================================================

class Autotile47:
    """Extracts exact 47-tile serrated blob lookup directly from an 11x5 Otterisk sheet."""

    def __init__(self, rel_path: str) -> None:
        sheet = load_hana_image(rel_path)
        px = sheet.load()
        self.tiles: dict[tuple[int, int, int, int, int, int, int, int], Image.Image] = {}
        self.cardinal_fallback: dict[tuple[int, int, int, int], Image.Image] = {}
        for r in range(5):
            for c in range(11):
                ox, oy = c * 16, r * 16
                if px[ox + 8, oy + 8][3] <= 200:
                    continue
                n = 1 if px[ox + 8, oy + 0][3] > 200 else 0
                e = 1 if px[ox + 15, oy + 8][3] > 200 else 0
                s = 1 if px[ox + 8, oy + 15][3] > 200 else 0
                w = 1 if px[ox + 0, oy + 8][3] > 200 else 0
                nw = 1 if (n and w and px[ox + 0, oy + 0][3] > 200) else 0
                ne = 1 if (n and e and px[ox + 15, oy + 0][3] > 200) else 0
                sw = 1 if (s and w and px[ox + 0, oy + 15][3] > 200) else 0
                se = 1 if (s and e and px[ox + 15, oy + 15][3] > 200) else 0
                tile = sheet.crop((ox, oy, ox + 16, oy + 16))
                self.tiles[(n, e, s, w, nw, ne, sw, se)] = tile
                self.cardinal_fallback.setdefault((n, e, s, w), tile)
        self.full_tile = sheet.crop((16, 16, 32, 32))

    def get_tile(self, mask: list[list[int]], x: int, y: int) -> Image.Image:
        h = len(mask)
        w = len(mask[0])

        def at(tx: int, ty: int) -> int:
            if tx < 0 or ty < 0 or tx >= w or ty >= h:
                return 1  # continue cleanly to map borders
            return 1 if mask[ty][tx] else 0

        n = at(x, y - 1)
        e = at(x + 1, y)
        s = at(x, y + 1)
        w_ = at(x - 1, y)
        nw = 1 if (n and w_ and at(x - 1, y - 1)) else 0
        ne = 1 if (n and e and at(x + 1, y - 1)) else 0
        sw = 1 if (s and w_ and at(x - 1, y + 1)) else 0
        se = 1 if (s and e and at(x + 1, y + 1)) else 0
        tile = self.tiles.get((n, e, s, w_, nw, ne, sw, se))
        if tile is not None:
            return tile
        return self.cardinal_fallback.get((n, e, s, w_), self.full_tile)


# ==============================================================================
# 1. Hana Character 8x4 (40x40) Compiler + Non-Bald Scholarly Professor Crafter
# ==============================================================================

def _hex(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


# Verified official Otterisk ramps from base_character/Color palette/color palette.png
RAMPS: dict[str, tuple[str, str, str]] = {
    "navy": ("#364996", "#4761ad", "#5782ba"),
    "sky": ("#5782ba", "#709fcf", "#8cbade"),
    "slate": ("#444a66", "#566178", "#6c8091"),
    "silver": ("#7b7d77", "#999991", "#b5b2ac"),
    "charcoal": ("#2f3b3d", "#464b4f", "#5c6163"),
    "tsinghua_purple": ("#683b8a", "#864ea6", "#a46abd"),
    "lavender": ("#5d59b3", "#7c75c9", "#a08fdb"),
    "rose": ("#a8487f", "#c4668c", "#db84a1"),
    "crimson": ("#8f3648", "#b04a58", "#cc6764"),
    "coral": ("#b04a58", "#cc6764", "#e38674"),
    "terracotta": ("#8a3c24", "#9e5333", "#bd6f42"),
    "apricot": ("#bd6f42", "#d48d57", "#e0ac6c"),
    "gold": ("#9e7a36", "#ba9745", "#ccb45c"),
    "mustard": ("#ba9745", "#ccb45c", "#e3d176"),
    "olive": ("#4b6c2e", "#6d8740", "#8aa355"),
    "mint": ("#4d8a7e", "#68a88e", "#8ac290"),
    "pine": ("#255461", "#346c70", "#4d8a7e"),
    "teal": ("#336c7a", "#438c91", "#5ba9a4"),
    "chestnut": ("#5c4644", "#785a55", "#9c756a"),
    "espresso": ("#5e4452", "#80575b", "#9e7565"),
    "warm_sand": ("#8a7b63", "#a3987a", "#bdb395"),
    "cream": ("#b39196", "#c9adab", "#decbbf"),
    "mauve": ("#614257", "#7a586a", "#997482"),
    "ivory": ("#b5b2ac", "#d4d0cd", "#ebf0ee"),
}

PREMADE_FILES: dict[str, str] = {
    "Angler": "base_character/Premade Character/Angler/angler - walk.png",
    "Farmer": "base_character/Premade Character/Farmer/farmer - walk.png",
    "Florist": "base_character/Premade Character/Florist/florist - walk.png",
    "Inn Keeper": "base_character/Premade Character/Inn Keeper/inn keeper - walk.png",
    "Merchant": "base_character/Premade Character/Merchant/merchant - walk.png",
    "Miner": "base_character/Premade Character/Miner/miner - walk.png",
    "Chef": "base_character/Premade Character/Chef/chef - walk.png",
}


def _swap_for_template(
    template: str,
    *,
    hair: str | None = None,
    primary: str | None = None,
    secondary: str | None = None,
    accent: str | None = None,
) -> dict[tuple[int, int, int], tuple[int, int, int]]:
    """Build exact lossless RGB swap map for a verified Hana premade character template."""
    lut: dict[tuple[int, int, int], tuple[int, int, int]] = {}

    def map_ramp(src_hexes: list[str], ramp_name: str | None) -> None:
        if not ramp_name:
            return
        dst = RAMPS[ramp_name]
        if len(src_hexes) == 1:
            lut[_hex(src_hexes[0])] = _hex(dst[1])
        elif len(src_hexes) == 2:
            lut[_hex(src_hexes[0])] = _hex(dst[0])
            lut[_hex(src_hexes[1])] = _hex(dst[2])
        else:
            for s, d_hex in zip(src_hexes, dst):
                lut[_hex(s)] = _hex(d_hex)

    if template == "Angler":
        map_ramp(["#5c4644", "#785a55"], hair)
        map_ramp(["#80575b", "#9e7565"], primary)
        map_ramp(["#b39196", "#c9adab"], secondary)
        map_ramp(["#464b4f"], accent)
    elif template == "Farmer":
        map_ramp(["#5782ba", "#709fcf"], primary)
        map_ramp(["#ca5d67", "#cc6764"], secondary)
        map_ramp(["#464b4f"], accent)
    elif template == "Florist":
        map_ramp(["#5c4644", "#70503a", "#785a55"], hair)
        map_ramp(["#8aa355", "#aabd68"], primary)
        map_ramp(["#e0ac6c", "#e8cd97"], accent)
        map_ramp(["#947d5f", "#998162", "#9e7565"], secondary)
    elif template == "Inn Keeper":
        map_ramp(["#9e5333", "#bd6f42"], hair)
        map_ramp(["#c9adab", "#decbbf"], primary)
        map_ramp(["#5c4644", "#785a55"], secondary)
        map_ramp(["#9a8588"], accent)
    elif template == "Merchant":
        map_ramp(["#4b6c2e", "#6d8740", "#8aa355"], primary)
        map_ramp(["#c9adab", "#decbbf"], secondary)
        map_ramp(["#5e4452", "#80575b", "#9e7565"], hair)
    elif template == "Miner":
        map_ramp(["#ba9745", "#ccb45c", "#e3d176"], accent)
        map_ramp(["#4d8a7e", "#68a88e"], primary)
        map_ramp(["#7a586a", "#997482"], secondary)
        map_ramp(["#785a55", "#9e7565"], hair)
    elif template == "Chef":
        map_ramp(["#99bab5", "#bed4c8", "#ebf0ee"], primary)
        map_ramp(["#333c3a"], hair)
    return lut


def _apply_professor_scholar_style(cell_20: Image.Image, direction: str, variant: str) -> Image.Image:
    """Pixel-craft a distinguished, non-bald glasses-wearing scholar Professor on full-hair Farmer.

    - Preserves Otterisk's exact 1px #2f3b3d outer outline and smooth 8-frame walk bob.
    - Full sculpted silver-grey (Prof. Shen) or warm salt-and-pepper chestnut (Prof. Lu) hair.
    - Crisp Otterisk white-lens spectacles matching Otterisk's own pixel art aesthetic.
    - Tailored academic blazer coat + white collared shirt V-front + crimson/gold tie + dark trousers!
    """
    im = cell_20.copy()
    px = im.load()
    w, h = im.size
    outline = _hex("#2f3b3d")

    # Detect exact walk bob offset (topmost opaque pixel y = 4, 5, or 6)
    top_y = min(y for y in range(h) for x in range(w) if px[x, y][3] > 128)
    bob = top_y - 4

    if variant == "prof_shen":
        # Prof. Shen Zhixing (Architecture / Humanities): silver-grey swept hair + navy academic blazer + crimson tie
        hair_dark = _hex("#7b7d77")
        hair_mid = _hex("#999991")
        hair_hi = _hex("#d4d0cd")
        coat_dark = _hex("#364996")
        coat_mid = _hex("#4761ad")
        shirt = _hex("#ebf0ee")
        tie = _hex("#b04a58")
        trouser = _hex("#444a66")
        frame_c = _hex("#2f3b3d")
        lens_c = _hex("#ebf0ee")
    else:
        # Prof. Lu Mingyuan (CS / AI): warm chestnut hair with subtle silver temples + tweed espresso coat + gold tie
        hair_dark = _hex("#5c4644")
        hair_mid = _hex("#785a55")
        hair_hi = _hex("#b5b2ac")  # distinguished salt-and-pepper highlight!
        coat_dark = _hex("#5e4452")
        coat_mid = _hex("#80575b")
        shirt = _hex("#decbbf")
        tie = _hex("#ba9745")
        trouser = _hex("#464b4f")
        frame_c = _hex("#444a66")
        lens_c = _hex("#ebf0ee")

    # 1. Refine Farmer's spiky hair tuft into a full, dignified scholarly parted coiffure (zero baldness!)
    # Smooth crown at row (4 + bob) so silhouette reads as refined academic hair instead of boyish tuft
    crown_y = 4 + bob
    if direction == "down":
        for x in (7, 8, 9, 10, 11, 12):
            px[x, crown_y] = outline + (255,)
        for x in (13, 14):
            if px[x, crown_y][3] > 128 and px[x, crown_y + 1][3] < 128:
                px[x, crown_y] = (0, 0, 0, 0)
    elif direction == "up":
        for x in (7, 8, 9, 10, 11, 12):
            px[x, crown_y] = outline + (255,)
    elif direction == "right":
        for x in (8, 9, 10, 11, 12, 13):
            px[x, crown_y] = outline + (255,)
        if px[14, crown_y][3] > 128:
            px[14, crown_y] = (0, 0, 0, 0)

    # Snapshot opacity for interior-pixel hair recoloring (keeps 1px #2f3b3d silhouette crisp!)
    orig_alpha = [[px[x, y][3] > 128 for x in range(w)] for y in range(h)]
    hair_max_y = (13 if direction == "up" else 9) + bob
    for y in range(crown_y + 1, min(h, hair_max_y + 1)):
        for x in range(1, w - 1):
            if not orig_alpha[y][x]:
                continue
            r, g, b, a = px[x, y]
            # Recolor dark hair pixels (#2f3b3d and #464b4f) that are NOT on the outer silhouette
            if (r, g, b) in (outline, _hex("#464b4f")):
                is_interior = (
                    y > 0 and orig_alpha[y - 1][x]
                    and y + 1 < h and orig_alpha[y + 1][x]
                    and orig_alpha[y][x - 1]
                    and orig_alpha[y][x + 1]
                )
                if is_interior:
                    if (r, g, b) == _hex("#464b4f") or y == crown_y + 1:
                        px[x, y] = hair_hi + (255,)
                    elif y <= crown_y + 3:
                        px[x, y] = hair_mid + (255,)
                    else:
                        px[x, y] = hair_dark + (255,)

    # Add distinguished scholarly bangs / sideburns slightly framing temple
    if direction == "down":
        for x in (6, 13):
            if 0 <= crown_y + 6 < h and orig_alpha[crown_y + 6][x]:
                px[x, crown_y + 6] = hair_dark + (255,)
    elif direction == "right":
        # Full side hair mass on back of head (x=6..9, y=6..11+bob)
        for y in range(crown_y + 2, min(h, crown_y + 8)):
            for x in range(6, 10):
                if orig_alpha[y][x] and px[x, y][:3] in (outline, _hex("#464b4f")):
                    if x > 5 and orig_alpha[y][x - 1] and y + 1 < h and orig_alpha[y + 1][x]:
                        px[x, y] = (hair_hi if y == crown_y + 2 else hair_mid if y <= crown_y + 4 else hair_dark) + (255,)

    # 2. Pixel-craft crisp Otterisk-style scholar spectacles!
    eye_y = 11 + bob
    if direction == "down" and eye_y + 1 < h:
        # Left & right lenses (2x2 white-glass highlight with dark pupil/frame + 1px nose bridge)
        # Farmer DOWN eyes sit at x=7 and x=12, y=11..12+bob
        px[6, eye_y] = frame_c + (255,)
        px[7, eye_y] = lens_c + (255,)
        px[8, eye_y] = frame_c + (255,)
        px[7, eye_y + 1] = frame_c + (255,)
        px[8, eye_y + 1] = lens_c + (255,)
        # Bridge
        px[9, eye_y] = frame_c + (255,)
        px[10, eye_y] = frame_c + (255,)
        # Right lens
        px[11, eye_y] = frame_c + (255,)
        px[12, eye_y] = lens_c + (255,)
        px[13, eye_y] = frame_c + (255,)
        px[11, eye_y + 1] = lens_c + (255,)
        px[12, eye_y + 1] = frame_c + (255,)
    elif direction == "right" and eye_y + 1 < h:
        # Side-profile spectacles (Farmer RIGHT eyes at x=10 and x=13, y=11..12+bob)
        # Temple arm along side of face
        px[9, eye_y] = frame_c + (255,)
        # Near lens
        px[10, eye_y] = frame_c + (255,)
        px[11, eye_y] = lens_c + (255,)
        px[10, eye_y + 1] = lens_c + (255,)
        px[11, eye_y + 1] = frame_c + (255,)
        # Bridge + far lens
        px[12, eye_y] = frame_c + (255,)
        px[13, eye_y] = lens_c + (255,)
        px[14, eye_y] = frame_c + (255,)
        px[13, eye_y + 1] = frame_c + (255,)

    # 3. Tailored Academic Blazer Coat + White Collared Shirt + Tie + Dark Trousers!
    torso_top = 15 + bob
    for y in range(torso_top, h):
        for x in range(w):
            r, g, b, a = px[x, y]
            if a < 128:
                continue
            # Preserve skin hands & dark #2f3b3d outlines
            if (r, g, b) in (outline, _hex("#e8cbac"), _hex("#e0a990"), _hex("#db8974")):
                continue
            # Recolor Farmer shirt/overalls into formal blazer & dark trousers
            if y >= 18:
                px[x, y] = trouser + (255,)
            else:
                px[x, y] = (coat_mid if (x + y) % 2 == 0 else coat_dark) + (255,)

    # Crisp white shirt V-front + academic tie/scarf on front & side views
    if direction == "down" and torso_top + 2 < h:
        px[9, torso_top] = shirt + (255,)
        px[10, torso_top] = shirt + (255,)
        px[9, torso_top + 1] = tie + (255,)
        px[10, torso_top + 1] = shirt + (255,)
        px[9, torso_top + 2] = tie + (255,)
        # Coat lapels flanking shirt
        px[8, torso_top] = coat_mid + (255,)
        px[11, torso_top] = coat_mid + (255,)
        px[8, torso_top + 1] = coat_mid + (255,)
        px[11, torso_top + 1] = coat_mid + (255,)
    elif direction == "right" and torso_top + 2 < h:
        px[11, torso_top] = shirt + (255,)
        px[12, torso_top] = shirt + (255,)
        px[11, torso_top + 1] = tie + (255,)
        px[12, torso_top + 1] = coat_mid + (255,)
        px[11, torso_top + 2] = tie + (255,)
    elif direction == "up" and torso_top + 1 < h:
        # Neat blazer collar at back of neck
        px[9, torso_top] = shirt + (255,)
        px[10, torso_top] = shirt + (255,)
        px[8, torso_top] = coat_dark + (255,)
        px[11, torso_top] = coat_dark + (255,)

    return im


def _apply_student_archetype(
    cell_20: Image.Image,
    direction: str,
    style: str,
    *,
    primary: str = "sky",
    secondary: str = "cream",
    accent: str = "navy",
    hair: str = "espresso",
) -> Image.Image:
    """Pixel-craft two distinct campus student silhouettes on Farmer's 8-frame walk base:

    1. `varsity_cap`: Sporty baseball cap with protruding front visor brim + color-block
       campus varsity hoodie/jacket + canvas campus backpack (visible on side & back views!).
    2. `grad_knit`: Youthful fluffy swept hair + slim wire glasses + preppy V-neck knit
       sweater vest over white collar + diagonal leather messenger satchel!
    """
    im = cell_20.copy()
    px = im.load()
    w, h = im.size
    outline = _hex("#2f3b3d")
    skin_set = {outline, _hex("#e8cbac"), _hex("#e0a990"), _hex("#db8974")}

    top_y = min(y for y in range(h) for x in range(w) if px[x, y][3] > 128)
    bob = top_y - 4
    crown_y = 4 + bob

    p_ramp = RAMPS.get(primary, RAMPS["sky"])
    s_ramp = RAMPS.get(secondary, RAMPS["cream"])
    a_ramp = RAMPS.get(accent, RAMPS["navy"])
    h_ramp = RAMPS.get(hair, RAMPS["espresso"])

    main_d, main_m = _hex(p_ramp[0]), _hex(p_ramp[1])
    main_hi = _hex(p_ramp[2]) if len(p_ramp) > 2 else main_m
    trim_d, trim_m = _hex(s_ramp[0]), _hex(s_ramp[1])
    acc_d, acc_m = _hex(a_ramp[0]), _hex(a_ramp[1])
    hair_d, hair_m = _hex(h_ramp[0]), _hex(h_ramp[1])

    orig_alpha = [[px[x, y][3] > 128 for x in range(w)] for y in range(h)]

    if style == "varsity_cap":
        # 1. Crisp Baseball Cap Dome (rows crown_y..crown_y+4) + Protruding Visor Brim!
        # Clean rounded cap crown
        for x in range(7, 13):
            px[x, crown_y] = outline + (255,)
        for x in (13, 14):
            if px[x, crown_y][3] > 128 and px[x, crown_y + 1][3] < 128:
                px[x, crown_y] = (0, 0, 0, 0)

        # Fill cap dome interior cleanly with bright sporty color + crisp white/cream center panel
        for y in range(crown_y + 1, min(h, crown_y + 5)):
            for x in range(1, w - 1):
                if not orig_alpha[y][x]:
                    continue
                if px[x, y][:3] in (outline, _hex("#464b4f")):
                    is_in = (
                        y > 0 and orig_alpha[y - 1][x]
                        and y + 1 < h and orig_alpha[y + 1][x]
                        and orig_alpha[y][x - 1]
                        and orig_alpha[y][x + 1]
                    )
                    if is_in:
                        if direction == "down" and y in (crown_y + 2, crown_y + 3) and x in (9, 10):
                            px[x, y] = trim_m + (255,)  # Crisp varsity front logo badge!
                        elif y == crown_y + 1:
                            px[x, y] = main_hi + (255,)
                        elif y <= crown_y + 3:
                            px[x, y] = main_m + (255,)
                        else:
                            px[x, y] = main_d + (255,)

        # Protruding Baseball Cap Visor Brim + Back Strap!
        brim_y = crown_y + 5
        if direction == "down" and brim_y + 1 < h:
            # Curved shadow visor overhanging forehead cleanly above eyes!
            for x in range(6, 14):
                px[x, brim_y] = main_d + (255,)
            px[5, brim_y] = outline + (255,)
            px[14, brim_y] = outline + (255,)
            for x in range(7, 13):
                px[x, brim_y + 1] = outline + (255,)
            # Youthful side hair tufts peeking under cap sides
            px[6, brim_y + 1] = hair_d + (255,)
            px[13, brim_y + 1] = hair_d + (255,)
        elif direction == "right" and brim_y + 1 < h:
            # Unmistakable 3px forward-jutting cap visor peak (x=14..16)!
            for x in range(12, 16):
                px[x, brim_y] = main_d + (255,)
            px[16, brim_y] = outline + (255,)
            for x in range(13, 16):
                px[x, brim_y - 1] = outline + (255,)
                px[x, brim_y + 1] = outline + (255,)
            # Hair peeking cleanly below back of cap
            for x in (6, 7, 8):
                if orig_alpha[brim_y + 1][x]:
                    px[x, brim_y + 1] = hair_m + (255,)
                if brim_y + 2 < h and orig_alpha[brim_y + 2][x]:
                    px[x, brim_y + 2] = hair_d + (255,)
        elif direction == "up" and brim_y + 2 < h:
            # Cap back adjustable strap cutout + hair underneath!
            for x in range(7, 13):
                px[x, brim_y] = main_d + (255,)
            px[9, brim_y] = trim_m + (255,)
            px[10, brim_y] = trim_m + (255,)
            for y in range(brim_y + 1, min(h, brim_y + 4)):
                for x in range(7, 13):
                    if orig_alpha[y][x] and px[x, y][:3] in (outline, _hex("#464b4f")):
                        if orig_alpha[y][x - 1] and orig_alpha[y][x + 1] and y + 1 < h and orig_alpha[y + 1][x]:
                            px[x, y] = (hair_m if y == brim_y + 1 else hair_d) + (255,)

        # 2. Color-Block Varsity Hoodie/Jacket + Dark Jeans!
        torso_top = 15 + bob
        for y in range(torso_top, h):
            for x in range(w):
                r, g, b, a = px[x, y]
                if a < 128 or (r, g, b) in skin_set:
                    continue
                if y >= 18:
                    px[x, y] = acc_d + (255,)  # Dark denim trousers
                else:
                    # Varsity jacket: contrast cream sleeves on outer edges, vibrant body in center!
                    if direction == "down" and x in (7, 12):
                        px[x, y] = trim_m + (255,)
                    elif direction == "down" and x in (9, 10) and y == torso_top:
                        px[x, y] = trim_m + (255,)  # Crisp hoodie drawstring/collar!
                    elif direction == "down" and x in (9, 10) and y == torso_top + 1:
                        px[x, y] = main_hi + (255,)
                    else:
                        px[x, y] = (main_m if y == torso_top else main_d) + (255,)

        # 3. Chunky Tan Canvas Campus Backpack (visible on Back `up` & Side `right`!)
        pack_hi = _hex("#cfa77c")
        pack_m = _hex("#b4875e")
        pack_d = _hex("#875f44")
        if direction == "up" and torso_top + 3 < h:
            # Square campus backpack strapped across back (x=7..12, y=torso_top-1..torso_top+3)
            for y in range(torso_top - 1, min(h, torso_top + 4)):
                for x in range(6, 14):
                    if x in (6, 13) or y in (torso_top - 1, torso_top + 3):
                        px[x, y] = outline + (255,)
                    elif y == torso_top:
                        px[x, y] = pack_hi + (255,)
                    elif y == torso_top + 1:
                        px[x, y] = (trim_m if x in (9, 10) else pack_m) + (255,)  # Pocket buckle!
                    else:
                        px[x, y] = pack_d + (255,)
        elif direction == "right" and torso_top + 3 < h:
            # Protruding canvas backpack on back (left side x=4..7, y=torso_top-1..torso_top+3)!
            for y in range(torso_top - 1, min(h, torso_top + 4)):
                for x in range(4, 8):
                    if x == 4 or y in (torso_top - 1, torso_top + 3):
                        px[x, y] = outline + (255,)
                    elif x == 5:
                        px[x, y] = pack_d + (255,)
                    else:
                        px[x, y] = (pack_hi if y == torso_top else pack_m) + (255,)
        elif direction == "down" and torso_top + 2 < h:
            # Backpack straps over shoulders on front view!
            px[8, torso_top] = pack_d + (255,)
            px[11, torso_top] = pack_d + (255,)
            px[8, torso_top + 1] = pack_m + (255,)
            px[11, torso_top + 1] = pack_m + (255,)

    elif style == "cozy_beanie":
        # Youthful, bright, ZERO-glasses campus student with ribbed knit beanie + oversized hoodie + bright scarf + backpack!
        # Completely distinct in BOTH silhouette and palette from the two dark-blazer glasses Professors!
        beanie_hi = _hex("#f2d06b") if primary in ("pine", "mint", "teal") else _hex("#e89a72")
        beanie_m = _hex("#d9a648") if primary in ("pine", "mint", "teal") else _hex("#cc7454")
        beanie_d = _hex("#a67630") if primary in ("pine", "mint", "teal") else _hex("#9c503c")
        if primary == "lavender":
            beanie_hi, beanie_m, beanie_d = _hex("#c2b0e8"), _hex("#9882cc"), _hex("#6c589c")

        # 1. Smooth Rounded Cozy Knit Beanie Hat (rows crown_y..crown_y+5) + Ribbed Folded Cuff!
        for x in range(7, 13):
            px[x, crown_y] = outline + (255,)
        for x in (13, 14):
            if px[x, crown_y][3] > 128 and px[x, crown_y + 1][3] < 128:
                px[x, crown_y] = (0, 0, 0, 0)
        if direction == "right":
            # Trim Farmer's boyish front hair spike cleanly so beanie crown stays nicely rounded in side profile!
            for tx in (13, 14):
                if px[tx, crown_y][3] > 128:
                    px[tx, crown_y] = (0, 0, 0, 0)
                if crown_y + 1 < h and tx == 14 and px[tx, crown_y + 1][3] > 128:
                    px[tx, crown_y + 1] = (0, 0, 0, 0)
        # Cute little centered knit pom-pom at crown apex
        if crown_y > 0:
            px[9, crown_y - 1] = outline + (255,)
            px[10, crown_y - 1] = outline + (255,)
            px[9, crown_y] = beanie_hi + (255,)
            px[10, crown_y] = beanie_m + (255,)

        cuff_y = crown_y + 4
        for y in range(crown_y + 1, min(h, cuff_y + 2)):
            for x in range(1, w - 1):
                if not orig_alpha[y][x]:
                    continue
                if px[x, y][:3] in (outline, _hex("#464b4f")):
                    is_in = (
                        y > 0 and orig_alpha[y - 1][x]
                        and y + 1 < h and orig_alpha[y + 1][x]
                        and orig_alpha[y][x - 1]
                        and orig_alpha[y][x + 1]
                    )
                    if is_in:
                        if y >= cuff_y:
                            # Crisp ribbed folded cuff band along forehead!
                            px[x, y] = (beanie_hi if x % 2 == 0 else beanie_d) + (255,)
                        elif y == crown_y + 1:
                            px[x, y] = beanie_hi + (255,)
                        elif y <= crown_y + 2:
                            px[x, y] = beanie_m + (255,)
                        else:
                            px[x, y] = beanie_d + (255,)
        # Warm light-chestnut fluffy bangs peeking cleanly below the knit beanie cuff (ZERO glasses!)
        bang_y = cuff_y + 2
        if direction == "down" and bang_y < h:
            for x in (6, 7, 12, 13):
                if orig_alpha[bang_y][x]:
                    px[x, bang_y] = hair_m + (255,)
        elif direction == "right" and bang_y + 1 < h:
            for x in (6, 7, 8):
                if orig_alpha[bang_y][x]:
                    px[x, bang_y] = hair_m + (255,)
                if orig_alpha[bang_y + 1][x]:
                    px[x, bang_y + 1] = hair_d + (255,)
        elif direction == "up" and bang_y + 2 < h:
            for y in range(cuff_y + 2, min(h, cuff_y + 5)):
                for x in range(7, 13):
                    if orig_alpha[y][x] and px[x, y][:3] in (outline, _hex("#464b4f")):
                        if orig_alpha[y][x - 1] and orig_alpha[y][x + 1] and y + 1 < h and orig_alpha[y + 1][x]:
                            px[x, y] = (hair_m if y == cuff_y + 2 else hair_d) + (255,)

        # 2. Bright Youthful Oversized Hoodie + Cozy Scarf Accent + Light-Blue Jeans!
        torso_top = 15 + bob
        jeans_c = _hex("#5782ba")  # Bright casual denim blue (far lighter than professor dark trousers!)
        for y in range(torso_top, h):
            for x in range(w):
                r, g, b, a = px[x, y]
                if a < 128 or (r, g, b) in skin_set:
                    continue
                if y >= 18:
                    px[x, y] = jeans_c + (255,)
                else:
                    px[x, y] = (main_hi if y == torso_top else main_m) + (255,)
        # Cozy bright contrast scarf wrapped around neck!
        if direction == "down" and torso_top + 2 < h:
            for x in range(7, 13):
                px[x, torso_top] = beanie_hi + (255,)
            px[10, torso_top + 1] = beanie_m + (255,)
            px[11, torso_top + 1] = beanie_hi + (255,)
            px[11, torso_top + 2] = beanie_m + (255,)
        elif direction == "right" and torso_top + 2 < h:
            for x in range(9, 13):
                px[x, torso_top] = beanie_hi + (255,)
            px[11, torso_top + 1] = beanie_m + (255,)
            # Casual cream tote/backpack on back
            for y in range(torso_top, min(h, torso_top + 3)):
                px[5, y] = outline + (255,)
                px[6, y] = trim_m + (255,)
        elif direction == "up" and torso_top + 2 < h:
            for x in range(7, 13):
                px[x, torso_top] = beanie_m + (255,)
            # Light cream campus backpack on back
            for y in range(torso_top + 1, min(h, torso_top + 4)):
                for x in range(7, 13):
                    if x in (7, 12) or y == torso_top + 3:
                        px[x, y] = outline + (255,)
                    else:
                        px[x, y] = trim_m + (255,)

    return im


# 26 distinct character appearance specs (ZERO bald templates, ZERO miner helmets!)
# student-1..student-17 map cleanly to the 17 Tsinghua all-core roster (2 profs, 1 counselor, 3 grads, 11 undergrads)
CHARACTER_RECIPES: dict[str, dict[str, Any]] = {
    "default":    {"label": "默认学生",       "tpl": "Farmer",     "student_style": "varsity_cap", "primary": "teal",      "secondary": "ivory",     "accent": "charcoal", "hair": "espresso"},
    # 2 Distinguished Non-Bald Professors (Zhaolan Courtyard)
    "student-1":  {"label": "沈知行教授",     "tpl": "Farmer",     "professor_style": "prof_shen"},
    "student-2":  {"label": "陆明远教授",     "tpl": "Farmer",     "professor_style": "prof_lu"},
    # 1 Counselor (Dorm 101)
    "student-3":  {"label": "周宁辅导员",     "tpl": "Inn Keeper", "hair": "chestnut",           "primary": "teal",      "secondary": "slate",    "accent": "gold"},
    # 3 Grad / PhD Students (Dorm 201..203)
    "student-4":  {"label": "陈宇（博士）",   "tpl": "Farmer",     "student_style": "cozy_beanie", "primary": "mint",      "secondary": "cream",     "accent": "sky",      "hair": "apricot"},
    "student-5":  {"label": "林夏（硕士）",   "tpl": "Inn Keeper", "hair": "terracotta",         "primary": "apricot",   "secondary": "espresso", "accent": "cream"},
    "student-6":  {"label": "孙可（硕士）",   "tpl": "Farmer",     "student_style": "cozy_beanie", "primary": "lavender",  "secondary": "ivory",     "accent": "sky",      "hair": "chestnut"},
    # 11 Undergrads (Dorm 301: 4, Dorm 302: 4, Dorm 303: 3 + 1 empty player bed)
    "student-7":  {"label": "王悦（本科301）", "tpl": "Florist",   "hair": "chestnut",           "primary": "tsinghua_purple", "secondary": "espresso", "accent": "gold"},
    "student-8":  {"label": "李沐（本科301）", "tpl": "Farmer",    "student_style": "varsity_cap", "primary": "sky",       "secondary": "ivory",     "accent": "navy",     "hair": "espresso"},
    "student-9":  {"label": "赵航（本科301）", "tpl": "Farmer",    "student_style": "varsity_cap", "primary": "crimson",   "secondary": "cream",     "accent": "charcoal", "hair": "chestnut"},
    "student-10": {"label": "苏晴（本科301）", "tpl": "Florist",   "hair": "espresso",           "primary": "mint",      "secondary": "warm_sand", "accent": "rose"},
    "student-11": {"label": "顾泽（本科302）", "tpl": "Farmer",    "student_style": "varsity_cap", "primary": "olive",     "secondary": "cream",     "accent": "espresso", "hair": "espresso"},
    "student-12": {"label": "许安（本科302）", "tpl": "Merchant",  "hair": "terracotta",         "primary": "crimson",   "secondary": "ivory",    "accent": "gold"},
    "student-13": {"label": "宋琪（本科302）", "tpl": "Inn Keeper", "hair": "mauve",             "primary": "rose",      "secondary": "slate",    "accent": "ivory"},
    "student-14": {"label": "唐墨（本科302）", "tpl": "Farmer",    "student_style": "varsity_cap", "primary": "terracotta", "secondary": "cream",   "accent": "charcoal", "hair": "espresso"},
    "student-15": {"label": "白露（本科303）", "tpl": "Florist",   "hair": "gold",               "primary": "sky",       "secondary": "warm_sand", "accent": "ivory"},
    "student-16": {"label": "程曦（本科303）", "tpl": "Merchant",  "hair": "espresso",           "primary": "teal",      "secondary": "cream",    "accent": "gold"},
    "student-17": {"label": "叶清（本科303）", "tpl": "Farmer",    "student_style": "varsity_cap", "primary": "tsinghua_purple", "secondary": "ivory", "accent": "navy", "hair": "chestnut"},
    # 8 extra skins for town25 compatibility & future player customization
    "student-18": {"label": "学生 18",        "tpl": "Inn Keeper", "hair": "gold",               "primary": "mustard",   "secondary": "espresso", "accent": "cream"},
    "student-19": {"label": "学生 19",        "tpl": "Farmer",     "student_style": "cozy_beanie", "primary": "coral",     "secondary": "ivory",     "accent": "sky",      "hair": "chestnut"},
    "student-20": {"label": "学生 20",        "tpl": "Florist",    "hair": "mauve",              "primary": "lavender",  "secondary": "slate",    "accent": "rose"},
    "student-21": {"label": "学生 21",        "tpl": "Angler",     "hair": "charcoal",           "primary": "slate",     "secondary": "cream",    "accent": "navy"},
    "student-22": {"label": "学生 22",        "tpl": "Merchant",   "hair": "chestnut",           "primary": "sky",       "secondary": "ivory",    "accent": "gold"},
    "student-23": {"label": "学生 23",        "tpl": "Farmer",     "student_style": "varsity_cap", "primary": "navy",      "secondary": "cream",     "accent": "espresso", "hair": "espresso"},
    "student-24": {"label": "学生 24",        "tpl": "Florist",    "hair": "terracotta",         "primary": "olive",     "secondary": "espresso", "accent": "mustard"},
    "student-25": {"label": "学生 25",        "tpl": "Chef",       "hair": "navy",               "primary": "ivory"},
}


def compile_hana_character_sheet(sprite_key: str, *, idle=False) -> Image.Image:
    """Compile a 320x160 (8 cols x 4 rows of 40x40) lossless palette-swapped spritesheet."""
    recipe = CHARACTER_RECIPES[sprite_key]
    tpl = recipe["tpl"]
    prof_style = recipe.get("professor_style")
    stu_style = recipe.get("student_style")
    src = load_hana_image(PREMADE_FILES[tpl].replace(" - walk.png"," - idle.png") if idle else PREMADE_FILES[tpl]).copy()

    if not prof_style and not stu_style:
        lut = _swap_for_template(
            tpl,
            hair=recipe.get("hair"),
            primary=recipe.get("primary"),
            secondary=recipe.get("secondary"),
            accent=recipe.get("accent"),
        )
        if lut:
            px = src.load()
            for y in range(src.height):
                for x in range(src.width):
                    r, g, b, a = px[x, y]
                    if a > 0 and (r, g, b) in lut:
                        nr, ng, nb = lut[(r, g, b)]
                        px[x, y] = (nr, ng, nb, a)

    # Row mapping: (target_row, source_row, flip_x, dir_name)
    row_plan = [
        (0, 1, False, "down"),
        (1, 0, True, "right"),   # style right, then mirror to left for exact symmetry!
        (2, 0, False, "right"),
        (3, 2, False, "up"),
    ]
    cols = 4 if idle else 8
    sheet = Image.new("RGBA", (cols * 40, 4 * 40), (0, 0, 0, 0))
    for dst_row, src_row, flip_x, dir_name in row_plan:
        for col in range(cols):
            cx = col * 79
            cy = src_row * 79
            cell_20 = src.crop((cx + 29, cy + 20, cx + 49, cy + 40))
            if prof_style:
                cell_20 = _apply_professor_scholar_style(cell_20, dir_name, prof_style)
            elif stu_style:
                cell_20 = _apply_student_archetype(
                    cell_20,
                    dir_name,
                    stu_style,
                    primary=recipe.get("primary", "sky"),
                    secondary=recipe.get("secondary", "ivory"),
                    accent=recipe.get("accent", "navy"),
                    hair=recipe.get("hair", "espresso"),
                )
            if flip_x:
                cell_20 = cell_20.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            cell_40 = cell_20.resize((40, 40), Image.Resampling.NEAREST)
            sheet.alpha_composite(cell_40, (col * 40, dst_row * 40))
    return sheet


# ==============================================================================
# 2. Hana 84x56 Tsinghua 2.5D Campus Map Compositor (Otterisk Fidelity!)
# ==============================================================================

def build_water_frames_strip(tile_dict: dict[str, Any]) -> Image.Image:
    """Build 8-frame 32x32 shimmering water animation strip (256x32)."""
    strip = Image.new("RGBA", (8 * OUT_TILE, OUT_TILE), (0, 0, 0, 0))
    pattern = tile_dict["outdoor"]["water_spring_shallow_pattern"]
    rx, ry, rw, rh = tile_dict["outdoor"]["water_center_rect"]
    for idx in range(1, 9):
        im = load_hana_image(pattern.format(frame=idx))
        tile_16 = im.crop((rx, ry, rx + rw, ry + rh))
        tile_32 = tile_16.resize((OUT_TILE, OUT_TILE), Image.Resampling.NEAREST)
        strip.alpha_composite(tile_32, ((idx - 1) * OUT_TILE, 0))
    return strip


def build_waterfall_frames_strip(tile_dict: dict[str, Any]) -> Image.Image:
    """Build 4-frame 64x128 (2x4 tiles) full-width symmetric waterfall strip (256x128) covering x=7..8, y=21..24."""
    wf = load_hana_image(tile_dict["outdoor"]["waterfall_sheet"])
    strip = Image.new("RGBA", (4 * 64, 128), (0, 0, 0, 0))

    def widen_22_to_32(src22: Image.Image) -> Image.Image:
        """Expand Otterisk 22px cascade seamlessly to exact 32px (full 2-tile width) with zero side gap."""
        h = src22.height
        out = Image.new("RGBA", (32, h), (0, 0, 0, 0))
        out.alpha_composite(src22.crop((0, 0, 6, h)), (0, 0))
        out.alpha_composite(src22.crop((6, 0, 16, h)), (6, 0))
        out.alpha_composite(src22.crop((6, 0, 16, h)), (16, 0))
        out.alpha_composite(src22.crop((16, 0, 22, h)), (26, 0))
        return out

    # Measured exact opaque bounds in Waterfall - c1.png (192x96):
    # Frame i (xb = i * 48): cascade x = xb+13..xb+35 (w=22), y = 10..43 (h=33); bottom foam y = 80..84 (h=4).
    for idx in range(4):
        xb = idx * 48
        src_fall = widen_22_to_32(wf.crop((xb + 13, 10, xb + 35, 43)))  # 32x33 animated cascade
        src_foam = widen_22_to_32(wf.crop((xb + 13, 80, xb + 35, 84)))  # 32x4 animated lower foam

        frame_nat = Image.new("RGBA", (32, 64), (0, 0, 0, 0))
        # Upper inlet (tile y=21, y_nat=0..16): smooth blue river feeding straight into cliff crest
        frame_nat.alpha_composite(src_fall.crop((0, 0, 32, 17)), (0, 0))
        # Vertical cliff face drop (tiles y=22..23, y_nat=15..48): full 32px wide streaming cascade!
        frame_nat.alpha_composite(src_fall, (0, 15))
        # Lower plunge extension into splash pool (tile y=24, y_nat=44..56)
        frame_nat.alpha_composite(src_fall.crop((0, 22, 32, 33)), (0, 44))
        frame_nat.alpha_composite(src_foam, (0, 54))

        # Crisp Otterisk cliff-crest foam & bottom billowing whitewater puffs spanning 100% left-to-right!
        fd = ImageDraw.Draw(frame_nat)
        phase = (idx * 3) % 8
        # Cliff-lip whitewater crest right at y_nat=15..18
        for cx in range(0, 32, 4):
            h_bump = 2 if ((cx + phase) % 8 < 4) else 1
            fd.rectangle([cx, 15, min(31, cx + 3), 15 + h_bump], fill=(224, 244, 248, 235))
        # Billowing splash clouds at plunge base y_nat=49..56 (full 32px width!)
        puffs = [
            (0, 50, 7, 55), (5, 49, 13, 55), (11, 50, 19, 56),
            (17, 49, 25, 55), (23, 50, 31, 55),
        ]
        for p_i, (x0, y0, x1, y1) in enumerate(puffs):
            dy = (idx + p_i) % 2
            fd.ellipse([x0, y0 + dy, x1, y1 + dy], fill=(210, 238, 244, 235))
            fd.ellipse([x0 + 1, y0 + dy, x1 - 1, y1 - 2 + dy], fill=(238, 250, 252, 245))
        # Soft turquoise-white surface shimmer ripples at y_nat=58..61
        for rx in range(2 + (idx % 3) * 2, 28, 7):
            fd.rectangle([rx, 58, min(30, rx + 3), 59], fill=(214, 240, 246, 210))

        frame_2x = frame_nat.resize((64, 128), Image.Resampling.NEAREST)
        strip.alpha_composite(frame_2x, (idx * 64, 0))
    return strip


# Variant order follows the existing, deterministic bed allocation in each room.
BED_STYLES = {
    "dorm-301-beds": ("bed_v_1", "bed_v_2", "bed_v_3", "bed_v_4"),
    "dorm-302-beds": ("bed_v_2", "bed_v_4", "bed_h_1", "bed_h_2"),
    "dorm-303-beds": ("bed_v_3", "bed_v_1", "bed_v_4", "bed_v_5"),
    "dorm-grad-201-bed": ("bed_v_1",),
    "dorm-grad-202-bed": ("bed_v_3",),
    "dorm-grad-203-bed": ("bed_v_4",),
    "dorm-counselor-101-bed": ("bed_v_2",),
    "zhaolan-prof-1-bed": ("bed_v_1",),
    "zhaolan-prof-2-bed": ("bed_v_3",),
}
BED_TINTS = {
    "bed_v_5": (182, 226, 214),  # 303 reserved bed
    "dorm-grad-201-bed": (168, 122, 92),
    "dorm-grad-202-bed": (114, 152, 198),
    "dorm-grad-203-bed": (148, 186, 134),
    "dorm-counselor-101-bed": (196, 146, 88),
    "zhaolan-prof-1-bed": (148, 92, 74),
    "zhaolan-prof-2-bed": (88, 118, 152),
}


def wooden_bench(facing: str) -> Image.Image:
    """Two views of the same oak bench, with the seat centres at y=10 and y=7."""
    # Keep the broad seat and bevel in the same muted wood ramp as the cafe tables.
    palette = {
        ".": (0, 0, 0, 0), "#": (47, 59, 61, 255), "d": (94, 68, 82, 255),
        "s": (128, 87, 91, 255), "m": (158, 117, 101, 255),
        "w": (186, 146, 115, 255), "h": (206, 166, 132, 255),
    }
    front = (
        "...##########################...",
        "..#hhhhhhhhhhhhhhhhhhhhhhhhhh#..",
        "..#wwwwwwwwwwwwwwwwwwwwwwwwwm#..",
        "..#wmwwwwwwwwwwwwwwwwwwwwwwmm#..",
        "..#mmmmmmmmmmmmmmmmmmmmmmmmms#..",
        "...#ss#..................#ss#...",
        "...#sm#..................#sm#...",
        "..##mmssssssssssssssssssssmm##..",
        ".#hmwwwwwwwwwwwwwwwwwwwwwwwwmm#.",
        ".#wwwwwwwwwwwwwwwwwwwwwwwwwwwm#.",
        "#hwwwwwwwwwwwwwwwwwwwwwwwwwwwmm#",
        "#wwwwwwwwwwwwwwwwwwwwwwwwwwwwwm#",
        "#mmmmmmmmmmmmmmmmmmmmmmmmmmmmms#",
        ".#ssssssssssssssssssssssssssss#.",
        "..#ds######################ds#..",
        "..#ms#....................#ms#..",
        "..#ss#....................#ss#..",
        "...##......................##...",
    )
    back = (
        "................................",
        "................................",
        "................................",
        "...##########################...",
        "..#hwwwwwwwwwwwwwwwwwwwwwwwwm#..",
        "..#wwwwwwwwwwwwwwwwwwwwwwwwwm#..",
        ".#wwwwwwwwwwwwwwwwwwwwwwwwwwwm#.",
        ".#wwwwwwwwwwwwwwwwwwwwwwwwwwwm#.",
        "#mmwwwwwwwwwwwwwwwwwwwwwwwwwwmm#",
        "#m############################m#",
        "##hhhhhhhhhhhhhhhhhhhhhhhhhhhh##",
        "#wmsdwwwwwwwwwwwwwwwwwwwwwwmsdm#",
        "#mwhdmmmmmmmmmmmmmmmmmmmmmmwhdm#",
        "#mmsdmmmmmmmmmmmmmmmmmmmmmmmsdm#",
        ".#msdssssssssssssssssssssssmsd#.",
        "..#ds######################ds#..",
        "..#ss#....................#ss#..",
        "...##......................##...",
    )
    rows = front if facing == "down" else back
    im = Image.new("RGBA", (len(rows[0]), len(rows)))
    im.putdata([palette[pixel] for row in rows for pixel in row])
    return im


def draw_furniture(base, manifest, tile_dict, records=None):
    """Align native usable regions to the slots, with no runtime sprite offsets."""
    props = tile_dict["indoor"]["props"]
    regions = tile_dict["use_regions"]
    for spot in manifest["spots"]:
        loc = spot["location_id"]
        slots = spot["slots"]
        grouped = set()
        for i, slot in enumerate(slots):
            kind, face = slot["kind"], slot["facing"]
            x, y = slot["x"], slot["y"]
            if not face or (x, y) in grouped:
                continue
            flip = False
            tint = None
            if kind == "bed":
                key = BED_STYLES[loc][i]
                hx, _ = map_gen.bed_head(x, y)
                if key.startswith("bed_h") != (hx != x):
                    raise ValueError(f"{loc}: bed orientation disagrees with headboard at {(x, y)}")
                flip = hx > x
                tint = BED_TINTS.get(loc, BED_TINTS.get(key))
            elif kind == "bench":
                key = "bench_" + face
            elif kind == "sofa":
                key = {"down": "sofa_green_2", "right": "sofa_green_side", "left": "sofa_single_side"}[face]
                flip = face == "left"
            elif loc == "canteen-dining-tables":
                key = "stool_blue"
                tint = (None, (224, 158, 128), (132, 186, 152), (186, 152, 212))[i % 4]
            elif face in ("left", "right"):
                key = "chair_side"
                flip = face == "left"
            elif loc == "xuetang-seminar-table":
                key = "chair_green_" + face
            else:
                key = "chair_" + face
                if kind == "auditorium_seat":
                    tint = (190, 62, 62)

            spec = regions[key]
            if kind == "bench":
                image = wooden_bench(face)
            else:
                image = crop_spec(props[spec.get("source", key)])
            if "size" in spec:
                image = image.resize(tuple(spec["size"]), Image.Resampling.NEAREST)
            if flip:
                image = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            if tint:
                image = tint_image(image, tint)

            # Rectangles are half-open native pixels, after resizing and before reflection.
            boxes = spec["boxes"]
            if flip:
                boxes = [(image.width-r, t, image.width-l, b) for l, t, r, b in boxes]
            members = [slot]
            if len(boxes) == 2:
                vertical = face in ("left", "right")
                candidates = [s for s in slots if s["kind"] == kind and s["facing"] == face
                              and (s["x"], s["y"]) not in grouped
                              and ((s["x"] == x and abs(s["y"]-y) == 1) if vertical
                                   else (s["y"] == y and abs(s["x"]-x) == 1))]
                if len(candidates) != 1:
                    raise ValueError(f"{loc}: expected a pair at {(x, y)}")
                members = sorted([slot, *candidates], key=lambda s: (s["y"], s["x"]))
            grouped.update((s["x"], s["y"]) for s in members)
            # Midpoints of the 26 Hana idle silhouettes relative to origin (20, 33.6).
            ref_y = -10.6 if kind == "bed" else -2.1
            x0 = sum((s["x"] + .5) * NAT_TILE - (l+r)/2
                     for s, (l, _, r, _) in zip(members, boxes, strict=True)) / len(members)
            y0 = sum((s["y"] + .5) * NAT_TILE + ref_y/2 - (t+b)/2
                     for s, (_, t, _, b) in zip(members, boxes, strict=True)) / len(members)
            origin = (round(x0), round(y0))
            base.alpha_composite(image, origin)
            if records is not None:
                records.append((loc, key, members, origin, boxes, image))


def compose_hana_tsinghua_layers(
    manifest: dict[str, Any],
    blueprint: dict[str, Any],
    tile_dict: dict[str, Any],
    *, furniture_records: list | None = None, prop_records: list | None = None, motion: list | None = None,
) -> tuple[Image.Image, Image.Image, Image.Image, Image.Image]:
    """Compose (base_2x, foreground_2x, water_frames_strip, waterfall_frames_strip)."""
    out_d = tile_dict["outdoor"]
    in_d = tile_dict["indoor"]
    floors_d = in_d["floors"]
    walls_tall_d = in_d["walls_tall"]
    props_d = in_d["props"]

    base = Image.new("RGBA", (WIDTH * NAT_TILE, HEIGHT * NAT_TILE), (0, 0, 0, 0))
    fg = Image.new("RGBA", (WIDTH * NAT_TILE, HEIGHT * NAT_TILE), (0, 0, 0, 0))

    at_spring = Autotile47(out_d["autotile_spring"])
    at_summer = Autotile47(out_d["autotile_summer"])
    at_fall = Autotile47(out_d["autotile_fall"])
    at_dirt = Autotile47(out_d["autotile_dirt"])

    t_grass_s1 = crop_spec(out_d["grass_spring"])
    t_grass_sum = crop_spec(out_d["grass_summer"])
    t_grass_f1 = crop_spec(out_d["grass_fall"])

    dirt_wall_im = load_hana_image(out_d["dirt_wall"])
    tex_im = load_hana_image(out_d["texture_sheet"])
    rocks_im = load_hana_image(out_d["rocks_sheet"])
    col_im = load_hana_image(in_d["column_sheet"])
    beam1_im = load_hana_image(in_d["beam_1"])
    beam5_im = load_hana_image(in_d["beam_5"])
    beam_ext_im = load_hana_image(in_d["beam_ext"])
    multi_im = load_hana_image(in_d["multilevel"])

    t_floors = {k: crop_spec(v) for k, v in floors_d.items()}
    # Slightly richer deeper floor variant for Old Library 1F lower floor so 2F vs 1F elevation pops!
    t_floor_lib_1f = tint_image(t_floors["wood_horiz"], (142, 102, 74), strength=0.22)
    t_walls_tall = {k: crop_spec(v) for k, v in walls_tall_d.items()}

    dirt_speckles = [tex_im.crop((c * 16, r * 16, c * 16 + 16, r * 16 + 16)) for r in (0, 1, 2) for c in (0, 1, 2, 3)]
    pebbles = [tex_im.crop((c * 16, r * 16, c * 16 + 16, r * 16 + 16)) for r in (3, 4) for c in (0, 1, 2, 3)]
    tufts_green = [tex_im.crop((c * 16, r * 16, c * 16 + 16, r * 16 + 16)) for r in (0, 1) for c in (4, 5, 6, 7, 8, 9, 10, 11)]
    tufts_autumn = [tex_im.crop((c * 16, r * 16, c * 16 + 16, r * 16 + 16)) for r in (3, 4) for c in (4, 5, 6, 7)]
    # Single-tile rock silhouettes. The previous y=128 row bisected 32px rocks.
    pond_rocks = [rocks_im.crop((x, 144, x + 16, 160)) for x in (64, 80, 96, 112, 48)]
    for rock in pond_rocks:
        x0, y0, x1, y1 = rock.getbbox()
        assert 0 < x0 < x1 < 16 and 0 < y0 < y1 < 16

    # Soft natural cobblestone & ceremonial marble flagstone tiles
    def make_cobble_tile(variant: int, ceremonial: bool) -> Image.Image:
        tile = Image.new("RGBA", (16, 16), (222, 214, 198, 255) if ceremonial else (206, 194, 170, 255))
        td = ImageDraw.Draw(tile)
        if ceremonial:
            td.rectangle([0, 0, 15, 15], fill=(224, 218, 206, 255))
            td.line([(0, 0), (15, 0)], fill=(186, 178, 164, 255))
            td.line([(0, 8), (15, 8)], fill=(186, 178, 164, 255))
            td.line([(0, 1), (15, 1)], fill=(238, 234, 226, 255))
            td.line([(0, 9), (15, 9)], fill=(238, 234, 226, 255))
            vx1 = 7 if variant % 2 == 0 else 11
            vx2 = 13 if variant % 2 == 0 else 4
            td.line([(vx1, 0), (vx1, 7)], fill=(186, 178, 164, 255))
            td.line([(vx2, 8), (vx2, 15)], fill=(186, 178, 164, 255))
            if variant == 1:
                td.rectangle([2, 3, 4, 4], fill=(210, 204, 192, 255))
        else:
            td.rectangle([0, 0, 15, 15], fill=(204, 190, 166, 255))
            td.line([(0, 0), (15, 0)], fill=(174, 160, 138, 255))
            td.line([(0, 8), (15, 8)], fill=(174, 160, 138, 255))
            td.line([(0, 1), (15, 1)], fill=(218, 208, 186, 255))
            td.line([(0, 9), (15, 9)], fill=(218, 208, 186, 255))
            vx1 = (5 + variant * 3) % 13 + 1
            vx2 = (11 + variant * 4) % 13 + 1
            td.line([(vx1, 0), (vx1, 7)], fill=(174, 160, 138, 255))
            td.line([(vx2, 8), (vx2, 15)], fill=(174, 160, 138, 255))
            px_dot = (3 + variant * 4) % 12
            px_dot2 = (px_dot + 5) % 12
            td.rectangle([px_dot, 4, px_dot + 1, 5], fill=(186, 170, 146, 255))
            td.rectangle([px_dot2, 12, px_dot2 + 1, 13], fill=(216, 206, 184, 255))
        return tile

    t_cobble = [make_cobble_tile(i, False) for i in range(3)]
    t_axis = [make_cobble_tile(i, True) for i in range(3)]

    ground = blueprint["ground"]
    walls = blueprint["walls"]
    arena_grid = blueprint["arena_grid"]
    water_mask = blueprint["water_mask"]
    fall_mask = blueprint["fall_mask"]
    summer_mask = blueprint["summer_mask"]
    doors_set = set(blueprint["doors"])

    # Dirt autotile mask covers all paths so serrated Otterisk earth edges softly buffer stone-vs-grass!
    dirt_mask = [[0 for _ in range(WIDTH)] for _ in range(HEIGHT)]
    for y in range(1, HEIGHT - 1):
        for x in range(1, WIDTH - 1):
            if ground[y][x] in (map_gen.GID_PATH_COBBLE, map_gen.GID_PATH_AXIS):
                dirt_mask[y][x] = 1

    # Organic early-autumn transition islands along Great Lawn & Ginkgo border
    blended_fall = [row[:] for row in fall_mask]
    for fx, fy in [
        (29, 39), (30, 39), (31, 39), (36, 39), (37, 39), (46, 39), (47, 39), (51, 39), (52, 39),
        (23, 39), (24, 39), (25, 39), (53, 39),
    ]:
        if ground[fy][fx] == map_gen.GID_GRASS_SPRING and not walls[fy][fx]:
            blended_fall[fy][fx] = 1
    for gx, gy in [
        (28, 42), (29, 42), (30, 42), (31, 42), (32, 42), (33, 42), (34, 42),
        (48, 42), (49, 42), (50, 42), (51, 42), (52, 42),
        (29, 43), (30, 43), (31, 43), (50, 43), (51, 43),
    ]:
        if ground[gy][gx] == map_gen.GID_GRASS_FALL and not walls[gy][gx]:
            blended_fall[gy][gx] = 0
    fall_mask = blended_fall

    # Restrict autotile overlays strictly to walkable grass tiles so road borders NEVER clip a square grass corner!
    summer_grass_mask = [
        [
            1 if (summer_mask[y][x] and ground[y][x] in (map_gen.GID_GRASS_SPRING, map_gen.GID_GRASS_FALL) and walls[y][x] == 0) else 0
            for x in range(WIDTH)
        ]
        for y in range(HEIGHT)
    ]
    fall_grass_mask = [
        [
            1 if (fall_mask[y][x] and ground[y][x] in (map_gen.GID_GRASS_SPRING, map_gen.GID_GRASS_FALL) and walls[y][x] == 0) else 0
            for x in range(WIDTH)
        ]
        for y in range(HEIGHT)
    ]

    arena_floor_map = {
        "old-library-hall": "wood_horiz",
        "old-library-carrel": "tile_marble",
        "auditorium-hall": "wood_diamond",
        "zijing-dorm-hall": "tile_stone",
        "zijing-washroom": "tile_ceramic",
        "dorm-counselor-101": "wood_woven",
        "dorm-grad-201": "wood_parquet",
        "dorm-grad-202": "wood_diag",
        "dorm-grad-203": "wood_horiz",
        "dorm-undergrad-301": "wood_vert",
        "dorm-undergrad-302": "wood_parquet",
        "dorm-undergrad-303": "wood_diag",
        "zijing-dining-hall": "tile_checker",
        "zijing-coffee-corner": "tile_stone",
        "xuetang-classroom": "wood_horiz",
        "xuetang-seminar": "tile_mosaic",
        "zhaolan-hall": "tile_stone",
        "zhaolan-prof-1": "wood_parquet",
        "zhaolan-prof-2": "wood_diamond",
    }

    bd = ImageDraw.Draw(base)

    def alpha_rect(target: Image.Image, x0: int, y0: int, x1: int, y1: int, rgba: tuple[int, int, int, int]) -> None:
        w_r, h_r = max(1, x1 - x0 + 1), max(1, y1 - y0 + 1)
        patch = Image.new("RGBA", (w_r, h_r), rgba)
        target.alpha_composite(patch, (x0, y0))

    def alpha_ellipse(target: Image.Image, x0: int, y0: int, x1: int, y1: int, rgba: tuple[int, int, int, int]) -> None:
        w_e, h_e = max(1, x1 - x0 + 1), max(1, y1 - y0 + 1)
        patch = Image.new("RGBA", (w_e, h_e), (0, 0, 0, 0))
        ImageDraw.Draw(patch).ellipse([0, 0, w_e - 1, h_e - 1], fill=rgba)
        target.alpha_composite(patch, (x0, y0))

    # ------------------------------------------------------------------
    # Pass 1: Outdoor 47-Tile Blob Autotiles + Soft Feathered Cobble-to-Grass Transitions + Indoor Floors
    # ------------------------------------------------------------------
    def _is_grass(gx: int, gy: int) -> bool:
        return 0 <= gx < WIDTH and 0 <= gy < HEIGHT and ground[gy][gx] in (map_gen.GID_GRASS_SPRING, map_gen.GID_GRASS_FALL) and walls[gy][gx] == 0

    for y in range(HEIGHT):
        for x in range(WIDTH):
            gid = ground[y][x]
            aid = arena_grid[y][x]
            px, py = x * NAT_TILE, y * NAT_TILE
            seed = (x * 73 + y * 137) % 29

            if water_mask[y][x] == 1 and gid in (map_gen.GID_WATER_POND, map_gen.GID_WATER_LILY):
                continue

            if gid in (map_gen.GID_GRASS_SPRING, map_gen.GID_GRASS_FALL):
                base.alpha_composite(t_grass_s1, (px, py))
                if summer_grass_mask[y][x]:
                    base.alpha_composite(at_summer.get_tile(summer_grass_mask, x, y), (px, py))
                if fall_grass_mask[y][x]:
                    base.alpha_composite(at_fall.get_tile(fall_grass_mask, x, y), (px, py))

                # Rich terrain details & soft transition pebbles/tufts along road verges!
                if not walls[y][x] and blueprint["collision"][y][x] == 0:
                    in_transition = (36 <= y <= 43 and 20 <= x <= 58)
                    near_path = any(
                        0 <= x + dx < WIDTH and 0 <= y + dy < HEIGHT
                        and ground[y + dy][x + dx] in (map_gen.GID_PATH_COBBLE, map_gen.GID_PATH_AXIS)
                        for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0))
                    )
                    if near_path and seed % 3 == 0:
                        base.alpha_composite(pebbles[seed % len(pebbles)], (px, py))
                    if fall_mask[y][x]:
                        if seed in (0, 5, 11, 17, 24):
                            base.alpha_composite(tufts_autumn[seed % len(tufts_autumn)], (px, py))
                        elif in_transition and seed in (2, 8, 14, 21):
                            base.alpha_composite(tufts_green[seed % len(tufts_green)], (px, py))
                        elif seed in (3, 19):
                            base.alpha_composite(pebbles[seed % len(pebbles)], (px, py))
                        if seed in (1, 7, 15, 23):
                            bd.rectangle([px + 3 + (seed % 7), py + 4, px + 5 + (seed % 7), py + 5], fill=(238, 196, 84, 230))
                            bd.rectangle([px + 10, py + 11, px + 11, py + 12], fill=(214, 142, 62, 225))
                    else:
                        if seed in (0, 4, 9, 15, 22):
                            base.alpha_composite(tufts_green[seed % len(tufts_green)], (px, py))
                        elif in_transition and seed in (2, 7, 13, 25):
                            base.alpha_composite(tufts_autumn[seed % len(tufts_autumn)], (px, py))
                        elif seed in (6, 18):
                            base.alpha_composite(pebbles[seed % len(pebbles)], (px, py))
                        elif seed == 12:
                            base.alpha_composite(dirt_speckles[seed % len(dirt_speckles)], (px, py))

            elif gid == map_gen.GID_PATH_COBBLE:
                # 1. Natural grass underneath + 2. Serrated Otterisk Dirt1 47-tile verge + 3. Feathered cobble core!
                base.alpha_composite(t_grass_f1 if fall_mask[y][x] else t_grass_s1, (px, py))
                base.alpha_composite(at_dirt.get_tile(dirt_mask, x, y), (px, py))
                # Pull cobblestone pavers inward by 3px on EVERY side that borders grass so the serrated
                # Otterisk dirt border & stepping stones create a natural, organic path-to-grass transition!
                pad_n = 4 if _is_grass(x, y - 1) else 0
                pad_s = 4 if _is_grass(x, y + 1) else 0
                pad_w = 4 if _is_grass(x - 1, y) else 0
                pad_e = 4 if _is_grass(x + 1, y) else 0
                c_tile = t_cobble[seed % 3].copy()
                # Softly chip corner stepping-stones on grass-facing edges for organic hand-laid feel
                cpx = c_tile.load()
                for cy in range(16):
                    for cx in range(16):
                        if cy < pad_n or cy >= 16 - pad_s or cx < pad_w or cx >= 16 - pad_e:
                            cpx[cx, cy] = (0, 0, 0, 0)
                        elif (
                            (pad_n and cy == pad_n and (cx + x * 3) % 5 == 0)
                            or (pad_s and cy == 15 - pad_s and (cx + x * 5) % 5 == 0)
                            or (pad_w and cx == pad_w and (cy + y * 3) % 5 == 0)
                            or (pad_e and cx == 15 - pad_e and (cy + y * 5) % 5 == 0)
                        ):
                            cpx[cx, cy] = (0, 0, 0, 0)
                base.alpha_composite(c_tile, (px, py))
                if seed in (0, 11, 22):
                    base.alpha_composite(pebbles[seed % len(pebbles)], (px, py))
                if y >= 41 and 21 <= x <= 56 and seed in (2, 8, 16, 24):
                    bd.rectangle([px + 4, py + 5, px + 6, py + 6], fill=(236, 188, 78, 220))
                    bd.rectangle([px + 11, py + 10, px + 12, py + 11], fill=(218, 148, 66, 210))

            elif gid == map_gen.GID_PATH_AXIS:
                # Ceremonial marble avenue softened with Dirt1 serrated shoulder where meeting lawn!
                base.alpha_composite(t_grass_f1 if fall_mask[y][x] else t_grass_s1, (px, py))
                base.alpha_composite(at_dirt.get_tile(dirt_mask, x, y), (px, py))
                pad_n = 3 if _is_grass(x, y - 1) else 0
                pad_s = 3 if _is_grass(x, y + 1) else 0
                pad_w = 3 if _is_grass(x - 1, y) else 0
                pad_e = 3 if _is_grass(x + 1, y) else 0
                a_tile = t_axis[seed % 3].crop((pad_w, pad_n, 16 - pad_e, 16 - pad_s))
                base.alpha_composite(a_tile, (px + pad_w, py + pad_n))
            elif gid in (map_gen.GID_BRIDGE_STONE, map_gen.GID_BRIDGE_WOOD):
                pass
            elif gid == map_gen.GID_FLOOR_CERAMIC:
                base.alpha_composite(t_floors["tile_ceramic"], (px, py))
            else:
                fkey = arena_floor_map.get(aid or "", "wood_vert")
                if aid == "old-library-hall" and y <= 8:
                    base.alpha_composite(t_floors["wood_vert"], (px, py))      # Bright 2F honey oak!
                elif aid == "old-library-hall" and y >= 11:
                    base.alpha_composite(t_floor_lib_1f, (px, py))             # Deeper 1F walnut-oak!
                elif aid == "zijing-dorm-hall" and y < 20:
                    base.alpha_composite(t_floors["wood_vert"], (px, py))
                else:
                    base.alpha_composite(t_floors[fkey], (px, py))

    # ------------------------------------------------------------------
    # Pass 2: 3D Pond Embankment Cliffs (Dirt Wall.png) + NW Full-Channel Waterfall Cliff!
    # ------------------------------------------------------------------
    dw_mid = dirt_wall_im.crop((16, 32, 32, 48))
    dw_top = dirt_wall_im.crop((16, 0, 32, 16))
    dw_l = dirt_wall_im.crop((0, 32, 16, 48))
    dw_r = dirt_wall_im.crop((32, 32, 48, 48))

    for y in range(1, HEIGHT - 1):
        for x in range(1, WIDTH - 1):
            if water_mask[y][x] == 1 and ground[y][x] in (map_gen.GID_WATER_POND, map_gen.GID_WATER_LILY):
                if (x, y) in ((7, 21), (8, 21), (7, 22), (8, 22), (7, 23), (8, 23), (7, 24), (8, 24)):
                    continue
                px, py = x * NAT_TILE, y * NAT_TILE
                if water_mask[y - 1][x] == 0:
                    base.alpha_composite(dw_mid.crop((0, 6, 16, 16)), (px, py))
                    bd.line([(px, py), (px + 15, py)], fill=(54, 72, 46, 220))
                    bd.rectangle([px, py + 10, px + 15, py + 11], fill=(196, 232, 242, 190))
                if water_mask[y + 1][x] == 0:
                    bd.rectangle([px, py + 13, px + 15, py + 15], fill=(144, 120, 92, 235))
                    bd.line([(px, py + 12), (px + 15, py + 12)], fill=(196, 232, 242, 180))
                if water_mask[y][x - 1] == 0:
                    bd.rectangle([px, py, px + 2, py + 15], fill=(124, 102, 78, 235))
                    bd.line([(px + 3, py), (px + 3, py + 15)], fill=(196, 232, 242, 165))
                if water_mask[y][x + 1] == 0:
                    bd.rectangle([px + 13, py, px + 15, py + 15], fill=(124, 102, 78, 235))
                    bd.line([(px + 12, py), (px + 12, py + 15)], fill=(196, 232, 242, 165))

    # Flanking 3D rocky dirt cliffs tightly framing the full-channel waterfall (x=6 & x=9, y=21..23)
    for cx, wall_p in [(6, dw_l), (9, dw_r)]:
        base.alpha_composite(t_grass_s1, (cx * NAT_TILE, 21 * NAT_TILE))
        base.alpha_composite(dw_top, (cx * NAT_TILE, 22 * NAT_TILE))
        base.alpha_composite(wall_p, (cx * NAT_TILE, 23 * NAT_TILE))
        bd.line([(cx * NAT_TILE, 22 * NAT_TILE), (cx * NAT_TILE + 15, 22 * NAT_TILE)], fill=(76, 118, 62, 240))
    base.alpha_composite(pond_rocks[0], (6 * NAT_TILE, 21 * NAT_TILE + 1))
    base.alpha_composite(pond_rocks[1], (9 * NAT_TILE, 21 * NAT_TILE + 1))
    base.alpha_composite(pond_rocks[3], (6 * NAT_TILE, 24 * NAT_TILE))
    base.alpha_composite(pond_rocks[4], (9 * NAT_TILE, 24 * NAT_TILE))
    base.alpha_composite(pond_rocks[2], (8 * NAT_TILE + 2, 25 * NAT_TILE))

    # ------------------------------------------------------------------
    # Pass 3: Symmetrical Stone Bridge & Symmetrical 44px Double-Railed Wood Boardwalks
    # ------------------------------------------------------------------
    st_deck = crop_spec(out_d["bridge_stone_deck"])
    st_rail_n = crop_spec(out_d["bridge_stone_rail_n"])
    st_rail_s = crop_spec(out_d["bridge_stone_rail_s"])
    for bx in (18, 22):
        base.alpha_composite(st_deck, (bx * NAT_TILE, 29 * NAT_TILE))
    base.alpha_composite(st_rail_n, (18 * NAT_TILE, 28 * NAT_TILE + 3))
    base.alpha_composite(st_rail_n.crop((16, 0, 64, 19)), (23 * NAT_TILE, 28 * NAT_TILE + 3))
    base.alpha_composite(st_rail_s, (18 * NAT_TILE, 30 * NAT_TILE + 7))
    base.alpha_composite(st_rail_s.crop((16, 0, 64, 19)), (23 * NAT_TILE, 30 * NAT_TILE + 7))

    wd_top = crop_spec(out_d["bridge_wood_v_top"])
    wd_mid = crop_spec(out_d["bridge_wood_v_mid"])
    wd_bot = crop_spec(out_d["bridge_wood_v_bot"])
    for y in range(32, 40):
        piece = wd_top if y == 32 else (wd_bot if y == 39 else wd_mid)
        base.alpha_composite(piece, (13 * NAT_TILE - 6, y * NAT_TILE))
    for y in range(21, 27):
        piece = wd_top if y == 21 else (wd_bot if y == 26 else wd_mid)
        base.alpha_composite(piece, (13 * NAT_TILE - 6, y * NAT_TILE))

    # ------------------------------------------------------------------
    # Pass 4: All 8 Water Lilies + All 8 Reeds + Clean Grey Pond Rocks
    # ------------------------------------------------------------------
    lilies = [crop_spec(s) for s in out_d["water_lilies"]]
    reeds = [crop_spec(s) for s in out_d["water_reeds"]]
    lily_spots = [
        (6, 26), (8, 26), (10, 24), (7, 28), (9, 28), (6, 33), (8, 35), (10, 36),
        (16, 24), (18, 25), (20, 26), (22, 27), (17, 34), (19, 35), (21, 33), (23, 32),
        (11, 34), (16, 36), (19, 27), (8, 32),
    ]
    for idx, (lx, ly) in enumerate(lily_spots):
        if water_mask[ly][lx] == 1 and ground[ly][lx] in (map_gen.GID_WATER_POND, map_gen.GID_WATER_LILY):
            if motion is not None:
                motion.append(("lily",idx%len(lilies),lx*NAT_TILE,ly*NAT_TILE,lilies[idx%len(lilies)]))
            else:
                base.alpha_composite(lilies[idx % len(lilies)], (lx * NAT_TILE, ly * NAT_TILE))
    reed_spots = [
        (5, 27), (6, 29), (5, 32), (7, 36), (11, 23), (16, 23), (22, 25), (23, 28),
        (23, 34), (20, 36), (15, 37), (10, 37),
    ]
    for idx, (rx, ry) in enumerate(reed_spots):
        if water_mask[ry][rx] == 1 and ground[ry][rx] in (map_gen.GID_WATER_POND, map_gen.GID_WATER_LILY):
            if motion is not None:
                motion.append(("reed",idx%len(reeds),rx*NAT_TILE,ry*NAT_TILE,reeds[idx%len(reeds)]))
            else:
                base.alpha_composite(reeds[idx % len(reeds)], (rx * NAT_TILE, ry * NAT_TILE))
    for rx, ry, ridx in [(10, 26, 0), (19, 24, 1), (10, 33, 2), (21, 35, 3)]:
        if water_mask[ry][rx] == 1:
            base.alpha_composite(pond_rocks[ridx], (rx * NAT_TILE, ry * NAT_TILE))

    # ------------------------------------------------------------------
    # Pass 5: Authentic 4-Step Otterisk Wood Beam Engine (Beam 1 + Beam 5 + Column + Beam ext)
    #   Step 1: Smooth, jointless directional-lit beams along straight wall tops & sides (图 1: Beam 1.png)
    #   Step 2: Protruding mortise-and-tenon joints STRICTLY at 90° bends & T-junctions (图 2: Beam 5.png)
    #   Step 3: Wider grounded wall footplates STRICTLY where vertical walls land on floor (图 2: Column.png)
    #   Step 4: Subtle break-notches on long uninterrupted beams >= 6 tiles (图 2: Beam ext.png)
    # ------------------------------------------------------------------
    bush_g1 = crop_spec(out_d["bush_green"])
    bush_g2 = crop_spec(out_d["bush_green_2"])
    bush_gf = crop_spec(out_d["bush_flower"])
    bush_f1 = crop_spec(out_d["bush_fall"])
    bush_f2 = crop_spec(out_d["bush_fall_2"])
    bush_ff = crop_spec(out_d["bush_fall_flower"])

    DARK_OUTLINE = (47, 59, 61)

    def trim_void_padding(tile: Image.Image) -> Image.Image:
        """Keep crisp 1px #2f3b3d beam outlines while stripping RPG-Maker dark void filler padding."""
        out = tile.copy()
        w_t, h_t = out.size
        src_px = tile.load()
        dst_px = out.load()
        for ty in range(h_t):
            for tx in range(w_t):
                r, g, b, a = src_px[tx, ty]
                if a == 0:
                    continue
                if (r, g, b) == DARK_OUTLINE:
                    near_wood = False
                    for dy in (-1, 0, 1):
                        for dx in (-1, 0, 1):
                            nx, ny = tx + dx, ty + dy
                            if 0 <= nx < w_t and 0 <= ny < h_t:
                                nr, ng, nb, na = src_px[nx, ny]
                                if na > 180 and (nr, ng, nb) != DARK_OUTLINE:
                                    near_wood = True
                                    break
                        if near_wood:
                            break
                    if not near_wood:
                        dst_px[tx, ty] = (0, 0, 0, 0)
        return out

    def match_beam_ext_palette(tile: Image.Image) -> Image.Image:
        """Remap Beam ext.png warm tint to exact Beam 1 / Beam 5 palette so break-notches blend seamlessly."""
        remap = {
            (194, 153, 121): (186, 146, 115),
            (162, 120, 106): (158, 117, 101),
            (140, 93, 100): (128, 87, 91),
            (113, 78, 97): (94, 68, 82),
            (51, 60, 58): DARK_OUTLINE,
        }
        out = tile.copy()
        px_b = out.load()
        for ty in range(out.height):
            for tx in range(out.width):
                r, g, b, a = px_b[tx, ty]
                if a < 180:
                    px_b[tx, ty] = (0, 0, 0, 0)
                elif (r, g, b) in remap:
                    nr, ng, nb = remap[(r, g, b)]
                    px_b[tx, ty] = (nr, ng, nb, 255)
        return trim_void_padding(out)

    # Step 1 sprites: Smooth jointless beams (Beam 1.png, exact directional top-lit / bottom-shaded!)
    smooth_h_top = trim_void_padding(beam1_im.crop((16, 6, 32, 15)))    # 16x9: top light tan -> shaded sienna bottom
    smooth_h_bot = trim_void_padding(beam1_im.crop((16, 34, 32, 44)))   # 16x10: south cutaway beam w/ deep plum bottom lip
    smooth_v = trim_void_padding(beam1_im.crop((8, 16, 14, 32)))        # 6x16: crisp 1px-outlined smooth vertical wood beam

    # Step 4 sprites: Official Otterisk break-notches (Beam ext.png, palette-matched & void-trimmed!)
    break_h_tops = [
        match_beam_ext_palette(beam_ext_im.crop((cx * 16, 6, cx * 16 + 16, 15)))
        for cx in (1, 4, 7, 10)
    ]
    break_h_bots = [
        match_beam_ext_palette(beam_ext_im.crop((cx * 16, 34, cx * 16 + 16, 44)))
        for cx in (1, 4, 7, 10)
    ]
    break_v_list = [
        match_beam_ext_palette(beam_ext_im.crop((cx * 16 + 8, 16, cx * 16 + 14, 32)))
        for cx in (0, 3, 6, 9)
    ]

    # Step 2 sprites: Protruding 90° mortise-and-tenon joints (Beam 5.png, aligned to exact vertical shaft x=5..10!)
    tenon_tl = trim_void_padding(beam5_im.crop((6, 5, 16, 15)))         # 10x10: paste at (px+3, py-1) -> shaft x=5..10!
    tenon_tr = tenon_tl.transpose(Image.Transpose.FLIP_LEFT_RIGHT)      # 10x10: paste at (px+3, py-1) -> right nub x=11..12!
    tenon_bl = trim_void_padding(beam5_im.crop((6, 33, 16, 46)))        # 10x13: paste at (px+3, py+1) -> shaft x=5..10!
    tenon_br = tenon_bl.transpose(Image.Transpose.FLIP_LEFT_RIGHT)      # 10x13: paste at (px+3, py+1) -> right nub x=11..12!
    # Symmetrical T-junction & cross tenon center blocks (shaft x=5..10, 1px top/bottom nub where open!)
    tenon_t_south = Image.new("RGBA", (10, 10), (0, 0, 0, 0))           # W + E + S (not N): top protruding nub, flush L/R
    tenon_t_south.alpha_composite(tenon_tl.crop((2, 0, 8, 10)), (2, 0))
    tenon_t_north = Image.new("RGBA", (10, 13), (0, 0, 0, 0))           # W + E + N (not S): bottom protruding nub, flush L/R
    tenon_t_north.alpha_composite(tenon_bl.crop((2, 0, 8, 13)), (2, 0))
    # Symmetrical double-eared vertical-turn tenon (墙壁拐向地面深浅交界处榫头, exact Beam 5 mirrored!)
    tenon_v_turn = Image.new("RGBA", (10, 9), (0, 0, 0, 0))
    _vt_l = tenon_tl.crop((0, 1, 5, 10))                                # Left 2px ear + half square mortise joint!
    tenon_v_turn.alpha_composite(_vt_l, (0, 0))
    tenon_v_turn.alpha_composite(_vt_l.transpose(Image.Transpose.FLIP_LEFT_RIGHT), (5, 0))
    # Flush 6px compact collar tenon for doorway jambs (zero protrusion into open doorway!)
    tenon_jamb_turn = tenon_v_turn.crop((2, 0, 8, 9))                   # Exact 6x9 square mortise joint!

    # Step 3 sprite: Clean 100% SYMMETRICAL grounded wall footplate (墙脚板, mirrored from clean left half -> ZERO right hook!)
    _fp_raw = trim_void_padding(col_im.crop((64 + 6, 48, 64 + 16, 60)))
    wall_footplate = Image.new("RGBA", (10, 12), (0, 0, 0, 0))
    _fp_left = _fp_raw.crop((0, 0, 5, 12))
    wall_footplate.alpha_composite(_fp_left, (0, 0))
    wall_footplate.alpha_composite(_fp_left.transpose(Image.Transpose.FLIP_LEFT_RIGHT), (5, 0))
    col_baseboard = col_im.crop((64, 13, 80, 21))                               # Outlined baseboard along wall-floor seam
    col_h_slim = col_im.crop((96, 51, 112, 61))                                 # Clean doorway lintel beam

    def wall_style_for(x: int, y: int, wgid: int) -> str:
        if wgid == map_gen.GID_WALL_REDBRICK:
            if y >= 42 and x <= 20:
                return "cream_stripe" if (x < 9 or x > 13) else "red_brick"
            return "red_brick"
        if wgid == map_gen.GID_WALL_CREAM:
            if 55 <= x <= 81 and 1 <= y <= 25:
                if y >= 12 and x >= 74:
                    return "cream_plaster"
                if 65 <= x <= 72:
                    return "cream_diamond"
                return "cream_pattern"
            return "cream_stripe"
        return "warm_wood_dark"

    def _is_building_wall(wx: int, wy: int) -> bool:
        return 0 <= wx < WIDTH and 0 <= wy < HEIGHT and walls[wy][wx] not in (0, map_gen.GID_WALL_HEDGE)

    def _indoor_floor_only(fx: int, fy: int) -> Image.Image | None:
        if 0 <= fx < WIDTH and 0 <= fy < HEIGHT and walls[fy][fx] == 0 and ground[fy][fx] >= map_gen.GID_FLOOR_OAK:
            aid_f = arena_grid[fy][fx]
            if aid_f == "old-library-hall" and fy <= 8:
                return t_floors["wood_vert"]
            if aid_f == "old-library-hall" and fy >= 11:
                return t_floor_lib_1f
            if aid_f == "zijing-dorm-hall" and fy < 20:
                return t_floors["wood_vert"]
            if ground[fy][fx] == map_gen.GID_FLOOR_CERAMIC:
                return t_floors["tile_ceramic"]
            return t_floors[arena_floor_map.get(aid_f or "", "wood_vert")]
        return None

    def _floor_for_tile(fx: int, fy: int) -> Image.Image:
        in_fl = _indoor_floor_only(fx, fy)
        if in_fl is not None:
            return in_fl
        if 0 <= fx < WIDTH and 0 <= fy < HEIGHT:
            # If (fx, fy) is itself a wall tile (e.g. T-junction horizontal neighbor), check adjacent indoor floor first!
            if _is_building_wall(fx, fy):
                for dx_s, dy_s in ((0, -1), (0, 1), (-1, 0), (1, 0)):
                    adj_fl = _indoor_floor_only(fx + dx_s, fy + dy_s)
                    if adj_fl is not None:
                        return adj_fl
            if ground[fy][fx] in (map_gen.GID_PATH_COBBLE, map_gen.GID_PATH_AXIS):
                return t_axis[0] if ground[fy][fx] == map_gen.GID_PATH_AXIS else t_cobble[0]
            if fall_mask[fy][fx]:
                return t_grass_f1
            if summer_mask[fy][fx]:
                return t_grass_sum
        return t_grass_s1

    # Pass 1B: Split ALL indoor/exterior doorway tiles cleanly along the exact wall centerline (px+8 / py+8)
    # Eliminates protruding floor stair-steps at Library Carrel, Dorm 101/203 Lobby, Canteen, Xuetang & Zhaolan doors!
    for dx_d, dy_d in doors_set:
        dpx, dpy = dx_d * NAT_TILE, dy_d * NAT_TILE
        w_n = _is_building_wall(dx_d, dy_d - 1)
        w_s = _is_building_wall(dx_d, dy_d + 1)
        w_w = _is_building_wall(dx_d - 1, dy_d)
        w_e = _is_building_wall(dx_d + 1, dy_d)
        if (w_n or w_s) and not (w_w or w_e):
            fl_l = _indoor_floor_only(dx_d - 1, dy_d)
            fl_r = _indoor_floor_only(dx_d + 1, dy_d)
            if fl_l is not None and fl_r is not None:
                base.alpha_composite(fl_l.crop((0, 0, 8, 16)), (dpx, dpy))
                base.alpha_composite(fl_r.crop((8, 0, 16, 16)), (dpx + 8, dpy))
        elif (w_w or w_e) and not (w_n or w_s):
            fl_u = _indoor_floor_only(dx_d, dy_d - 1)
            fl_dn = _indoor_floor_only(dx_d, dy_d + 1)
            if fl_u is not None and fl_dn is not None:
                base.alpha_composite(fl_u.crop((0, 0, 16, 8)), (dpx, dpy))
                base.alpha_composite(fl_dn.crop((0, 8, 16, 16)), (dpx, dpy + 8))

    # Step 5A: Detect ALL 2-tile-tall north wall wallpaper columns, 1-tile partitions & structural beam skeleton
    is_north_top = [[False for _ in range(WIDTH)] for _ in range(HEIGHT)]
    for y in range(HEIGHT - 2):
        for x in range(WIDTH):
            if not _is_building_wall(x, y) or not _is_building_wall(x, y + 1):
                continue
            if (
                walls[y + 2][x] == 0
                and ground[y + 2][x] >= map_gen.GID_FLOOR_OAK
                and (_is_building_wall(x - 1, y) or _is_building_wall(x + 1, y))
            ):
                is_north_top[y][x] = True

    t_junction_tops: set[tuple[int, int]] = set()
    for y in range(HEIGHT - 2):
        for x in range(1, WIDTH - 1):
            if not is_north_top[y][x] and _is_building_wall(x, y) and _is_building_wall(x, y + 1):
                if is_north_top[y][x - 1] and is_north_top[y][x + 1]:
                    is_north_top[y][x] = True
                    t_junction_tops.add((x, y))

    # Lower wallpaper strip tiles (NOT part of the structural beam skeleton!)
    is_wallpaper_only = [[False for _ in range(WIDTH)] for _ in range(HEIGHT)]
    for y in range(1, HEIGHT):
        for x in range(WIDTH):
            if is_north_top[y - 1][x] and not _is_building_wall(x, y + 1) and not is_north_top[y][x]:
                is_wallpaper_only[y][x] = True

    is_skel = [
        [_is_building_wall(x, y) and not is_wallpaper_only[y][x] for x in range(WIDTH)]
        for y in range(HEIGHT)
    ]

    # Precompute 1-tile horizontal interior partitions (e.g. Dorm y=9, Zhaolan y=47) so ALL corners & T-junctions match!
    is_1tile_part = [[False for _ in range(WIDTH)] for _ in range(HEIGHT)]
    for y in range(HEIGHT - 1):
        for x in range(WIDTH):
            if (
                is_skel[y][x]
                and not is_north_top[y][x]
                and not (x > 0 and is_north_top[y][x - 1])
                and not (x + 1 < WIDTH and is_north_top[y][x + 1])
                and walls[y + 1][x] == 0
                and ground[y + 1][x] >= map_gen.GID_FLOOR_OAK
                and ((x > 0 and is_skel[y][x - 1]) or (x + 1 < WIDTH and is_skel[y][x + 1]))
            ):
                is_1tile_part[y][x] = True

    # Step 5B: Pre-compute Step 4 long-beam break-notch positions — SPARINGLY (~50% fewer: runs >= 9, alternating!)
    break_h_tiles: dict[tuple[int, int], int] = {}
    break_v_tiles: dict[tuple[int, int], int] = {}
    h_run_count = 0
    for y in range(HEIGHT):
        run: list[int] = []
        for x in range(WIDTH + 1):
            pure_h = (
                x < WIDTH
                and is_skel[y][x]
                and (x > 0 and is_skel[y][x - 1])
                and (x + 1 < WIDTH and is_skel[y][x + 1])
                and not (y > 0 and is_skel[y - 1][x])
                and not (y + 1 < HEIGHT and is_skel[y + 1][x])
            )
            if pure_h:
                run.append(x)
            else:
                if len(run) >= 9:
                    if h_run_count % 2 == 0 or len(run) >= 14:
                        idx_pick = run[(len(run) * 2) // 3]
                        break_h_tiles[(idx_pick, y)] = (idx_pick + y) % 4
                    h_run_count += 1
                run = []

    v_run_count = 0
    for x in range(WIDTH):
        run_y: list[int] = []
        for y in range(HEIGHT + 1):
            pure_v = (
                y < HEIGHT
                and is_skel[y][x]
                and (y > 0 and is_skel[y - 1][x])
                and (y + 1 < HEIGHT and is_skel[y + 1][x])
                and not (x > 0 and is_skel[y][x - 1])
                and not (x + 1 < WIDTH and is_skel[y][x + 1])
            )
            if pure_v:
                run_y.append(y)
            else:
                if len(run_y) >= 9:
                    if v_run_count % 2 == 0:
                        yp = run_y[len(run_y) // 2]
                        break_v_tiles[(x, yp)] = (x + yp) % 4
                    v_run_count += 1
                run_y = []

    # Step 5C: Render perimeter hedges, 2-tile wallpapers + baseboards, and clean room-matched wall backings
    for y in range(HEIGHT):
        for x in range(WIDTH):
            wgid = walls[y][x]
            if not wgid:
                continue
            px, py = x * NAT_TILE, y * NAT_TILE
            if wgid == map_gen.GID_WALL_HEDGE:
                is_fall_zone = (y >= 41)
                base.alpha_composite(t_grass_f1 if is_fall_zone else t_grass_s1, (px, py))
                if is_fall_zone:
                    b_im = bush_ff if (x + y) % 9 == 0 else (bush_f1 if (x + y) % 2 == 0 else bush_f2)
                else:
                    if (x * 7 + y * 3) % 13 == 0:
                        b_im = bush_f1
                    else:
                        b_im = bush_gf if (x + y) % 7 == 0 else (bush_g1 if (x + y) % 2 == 0 else bush_g2)
                base.alpha_composite(b_im, (px + 2, py + 2))
                continue

            if is_north_top[y][x]:
                wkey = wall_style_for(x, y, wgid)
                # Solid wall-tone fill behind top beam + full 2-tile Otterisk wallpaper!
                base.alpha_composite(t_walls_tall[wkey].crop((0, 12, 16, 28)), (px, py))
                base.alpha_composite(t_walls_tall[wkey], (px, py))
                if (x, y) not in t_junction_tops:
                    # Flush Otterisk baseboard (5 opaque rows: py+27..py+31 -> ZERO exposed wallpaper below!)
                    base.alpha_composite(col_baseboard, (px, py + 27))
                    if y + 2 < HEIGHT and ground[y + 2][x] >= map_gen.GID_FLOOR_OAK:
                        alpha_rect(base, px, (y + 2) * NAT_TILE, px + 15, (y + 2) * NAT_TILE + 1, (34, 24, 22, 56))
                    # Finish exposed vertical side edge of stepped brick/wood walls (e.g. Auditorium (34,11)/(49,11))!
                    if x + 1 < WIDTH and walls[y + 1][x + 1] == 0 and ground[y + 1][x + 1] >= map_gen.GID_FLOOR_OAK:
                        bd.line([(px + 15, py + 10), (px + 15, py + 31)], fill=(47, 59, 61, 240))
                    if x > 0 and walls[y + 1][x - 1] == 0 and ground[y + 1][x - 1] >= map_gen.GID_FLOOR_OAK:
                        bd.line([(px, py + 10), (px, py + 31)], fill=(47, 59, 61, 240))
                continue

            if is_wallpaper_only[y][x]:
                continue

            # Paint accurate exterior-grass / interior-floor backing beneath thin beam skeleton tiles!
            sn = y > 0 and is_skel[y - 1][x]
            ss = y + 1 < HEIGHT and is_skel[y + 1][x]
            sw = x > 0 and is_skel[y][x - 1]
            se = x + 1 < WIDTH and is_skel[y][x + 1]
            fl_w = _floor_for_tile(x - 1, y)
            fl_e = _floor_for_tile(x + 1, y)
            fl_n = _floor_for_tile(x, y - 1)
            fl_s = _floor_for_tile(x, y + 1)

            if (sn or ss) and not (sw or se):
                # Pure vertical wall: left half matches West tile, right half matches East tile!
                base.alpha_composite(fl_w.crop((0, 0, 8, 16)), (px, py))
                base.alpha_composite(fl_e.crop((8, 0, 16, 16)), (px + 8, py))
                # If west/east is a 2-tile wallpaper lower row, extend crisp wallpaper & flush baseboard right up to vertical shaft!
                if x + 1 < WIDTH and is_wallpaper_only[y][x + 1]:
                    wkey_r = wall_style_for(x + 1, y - 1, walls[y - 1][x + 1])
                    base.alpha_composite(t_walls_tall[wkey_r].crop((8, 16, 16, 32)), (px + 8, py))
                    base.alpha_composite(col_baseboard.crop((8, 0, 16, 8)), (px + 8, py + 11))
                if x > 0 and is_wallpaper_only[y][x - 1]:
                    wkey_l = wall_style_for(x - 1, y - 1, walls[y - 1][x - 1])
                    base.alpha_composite(t_walls_tall[wkey_l].crop((0, 16, 8, 32)), (px, py))
                    base.alpha_composite(col_baseboard.crop((0, 0, 8, 8)), (px, py + 11))
            elif (sw or se) and not (sn or ss):
                # Pure horizontal cutaway / 1-tile partition wall!
                if is_1tile_part[y][x]:
                    # 1-tile indoor partition (e.g. Dorm y=9, Zhaolan y=47): tall stately 18px wall face (py+6..py+23)
                    # with flush Otterisk baseboard (py+19..py+23 -> ZERO exposed wallpaper below!)
                    wkey = wall_style_for(x, y, wgid)
                    base.alpha_composite(t_walls_tall[wkey].crop((0, 14, 16, 32)), (px, py + 6))
                    base.alpha_composite(col_baseboard, (px, py + 19))
                    alpha_rect(base, px, py + 24, px + 15, py + 25, (34, 24, 22, 56))
                else:
                    # South outer cutaway wall: top half indoor floor, bottom half exterior grass!
                    base.alpha_composite(fl_n.crop((0, 0, 16, 8)), (px, py))
                    base.alpha_composite(fl_s.crop((0, 8, 16, 16)), (px, py + 8))
            else:
                # 90° corner or T-junction backing: exact per-quadrant exterior vs interior matching!
                tl_f = (_indoor_floor_only(x - 1, y - 1) if (sn and sw) else None) or (fl_n if not sn else fl_w)
                tr_f = (_indoor_floor_only(x + 1, y - 1) if (sn and se) else None) or (fl_n if not sn else fl_e)
                bl_f = (_indoor_floor_only(x - 1, y + 1) if (ss and sw) else None) or (fl_s if not ss else fl_w)
                br_f = (_indoor_floor_only(x + 1, y + 1) if (ss and se) else None) or (fl_s if not ss else fl_e)
                base.alpha_composite(tl_f.crop((0, 0, 8, 8)), (px, py))
                base.alpha_composite(tr_f.crop((8, 0, 16, 8)), (px + 8, py))
                base.alpha_composite(bl_f.crop((0, 8, 8, 16)), (px, py + 8))
                base.alpha_composite(br_f.crop((8, 8, 16, 16)), (px + 8, py + 8))

                # Adjacent to a 2-tile north wall top: fill FULL solid wallpaper (0..16) on wall side -> ZERO grass triangle!
                if x + 1 < WIDTH and is_north_top[y][x + 1]:
                    wkey_r = wall_style_for(x + 1, y, walls[y][x + 1])
                    base.alpha_composite(t_walls_tall[wkey_r].crop((8, 12, 16, 28)), (px + 8, py))
                if x > 0 and is_north_top[y][x - 1]:
                    wkey_l = wall_style_for(x - 1, y, walls[y][x - 1])
                    base.alpha_composite(t_walls_tall[wkey_l].crop((0, 12, 8, 28)), (px, py))

                # Corner / T-junction along a 1-tile interior partition (e.g. Dorm y=9 (55,9)/(64,9)/(73,9)/(81,9)):
                # extend matching tall 18px wallpaper strip (py+6..py+23) + baseboard + shadow cleanly behind tenon!
                part_l = x > 0 and is_1tile_part[y][x - 1]
                part_r = x + 1 < WIDTH and is_1tile_part[y][x + 1]
                if is_1tile_part[y][x] or part_l or part_r:
                    wkey_p = wall_style_for(
                        x - 1 if part_l else (x + 1 if part_r else x),
                        y,
                        walls[y][x - 1] if part_l else (walls[y][x + 1] if part_r else wgid),
                    )
                    px0_p = 0 if (part_l or is_1tile_part[y][x]) else 6
                    px1_p = 16 if (part_r or is_1tile_part[y][x]) else 10
                    if px1_p > px0_p:
                        base.alpha_composite(
                            t_walls_tall[wkey_p].crop((px0_p, 14, px1_p, 32)),
                            (px + px0_p, py + 6),
                        )
                        base.alpha_composite(col_baseboard.crop((px0_p, 0, px1_p, 8)), (px + px0_p, py + 19))
                        if y + 1 < HEIGHT and not _is_building_wall(x, y + 1):
                            alpha_rect(base, px + px0_p, py + 24, px + px1_p - 1, py + 25, (34, 24, 22, 56))
                        elif part_l and x > 0 and not _is_building_wall(x - 1, y + 1):
                            alpha_rect(base, px, py + 24, px + 5, py + 25, (34, 24, 22, 56))
                        elif part_r and x + 1 < WIDTH and not _is_building_wall(x + 1, y + 1):
                            alpha_rect(base, px + 10, py + 24, px + 15, py + 25, (34, 24, 22, 56))

    # Step 5D (STEP 1 + STEP 4): Draw smooth jointless Otterisk beams (Beam 1.png) with sparing break-notches (Beam ext.png)!
    corner_tenons: list[tuple[int, int, bool, bool, bool, bool, bool]] = []
    footplates: list[tuple[int, int]] = []

    for y in range(HEIGHT):
        for x in range(WIDTH):
            if not is_skel[y][x]:
                continue
            px, py = x * NAT_TILE, y * NAT_TILE
            sn = y > 0 and is_skel[y - 1][x]
            ss = y + 1 < HEIGHT and is_skel[y + 1][x]
            sw = x > 0 and is_skel[y][x - 1]
            se = x + 1 < WIDTH and is_skel[y][x + 1]

            is_top_row = is_north_top[y][x] or (x > 0 and is_north_top[y][x - 1]) or (x + 1 < WIDTH and is_north_top[y][x + 1])
            touches_1tile_part = is_1tile_part[y][x] or (x > 0 and is_1tile_part[y][x - 1]) or (x + 1 < WIDTH and is_1tile_part[y][x + 1])
            use_top_style = is_top_row or touches_1tile_part
            h_y = py if use_top_style else py + 2

            # 1) Horizontal beam stroke (smooth or Step 4 long-beam break-notch!)
            if sw or se:
                b_idx = break_h_tiles.get((x, y))
                if b_idx is not None:
                    h_im = break_h_tops[b_idx] if use_top_style else break_h_bots[b_idx]
                else:
                    h_im = smooth_h_top if use_top_style else smooth_h_bot
                # Clip cleanly to center shaft at corners so beam never pokes out past a 90° bend!
                x_start = 0 if sw else 5
                x_end = 16 if se else 11
                if not sn and not ss:
                    # Open horizontal doorway end: extend smoothly right up to doorway edge + crisp 1px dark cap!
                    x_start = 0
                    x_end = 16
                base.alpha_composite(h_im.crop((x_start, 0, x_end, h_im.height)), (px + x_start, h_y))
                if not sn and not ss:
                    if not sw:
                        bd.line([(px, h_y), (px, h_y + h_im.height - 1)], fill=(47, 59, 61, 255))
                    if not se:
                        bd.line([(px + 15, h_y), (px + 15, h_y + h_im.height - 1)], fill=(47, 59, 61, 255))

            # 2) Vertical beam stroke (smooth or Step 4 long-beam break-notch!) + directional right-side floor shadow!
            if sn or ss:
                bv_idx = break_v_tiles.get((x, y))
                v_im = break_v_list[bv_idx] if bv_idx is not None else smooth_v
                y_start = 0 if sn else (h_y - py + 3 if (sw or se) else 0)
                y_end = 16 if ss else (h_y - py + 7 if (sw or se) else 12)
                if y_end > y_start:
                    base.alpha_composite(v_im.crop((0, y_start, 6, y_end)), (px + 5, py + y_start))
                # Consistent directional cast shadow (top-left light -> 2px soft shadow on EAST indoor floor!)
                if x + 1 < WIDTH and walls[y][x + 1] == 0 and ground[y][x + 1] >= map_gen.GID_FLOOR_OAK:
                    alpha_rect(base, px + 11, py + y_start, px + 13, py + y_end - 1, (34, 24, 22, 46))
                # Cap top of a vertical partition starting freshly below a vertical doorway
                if not sn and not sw and not se:
                    bd.line([(px + 5, py), (px + 10, py)], fill=(47, 59, 61, 255))

            # Classify Step 2 (90° corner/T-junction tenon!) vs Step 3 (vertical wall landing on floor!)
            if (sn or ss) and (sw or se):
                corner_tenons.append((x, y, sn, ss, sw, se, use_top_style))
            elif sn and not ss and not sw and not se:
                footplates.append((x, y))

    # Step 5E (STEP 2): Stamp protruding mortise-and-tenon joints (Beam 5.png) STRICTLY at 90° bends & T-junctions!
    for cx, cy, sn, ss, sw, se, use_top_style in corner_tenons:
        px, py = cx * NAT_TILE, cy * NAT_TILE
        y_top = py - 1
        y_bot = py - 1 if use_top_style else py + 1
        if not sn and ss and not sw and se:
            # Top-Left 90° bend
            base.alpha_composite(tenon_tl, (px + 3, y_top))
        elif not sn and ss and sw and not se:
            # Top-Right 90° bend
            base.alpha_composite(tenon_tr, (px + 3, y_top))
        elif sn and not ss and not sw and se:
            # Bottom-Left 90° bend (or concave north-wall bend aligned to py!)
            base.alpha_composite(tenon_bl, (px + 3, y_bot))
        elif sn and not ss and sw and not se:
            # Bottom-Right 90° bend (or concave north-wall bend aligned to py!)
            base.alpha_composite(tenon_br, (px + 3, y_bot))
        elif sn and ss and not sw and se:
            # T-East junction (stepped wing right / vertical partition) -> protruding nub on open West side!
            base.alpha_composite(tenon_tl, (px + 3, y_top if use_top_style else py + 1))
        elif sn and ss and sw and not se:
            # T-West junction (stepped wing left) -> protruding nub on open East side!
            base.alpha_composite(tenon_tr, (px + 3, y_top if use_top_style else py + 1))
        elif not sn and ss and sw and se:
            # T-South junction (north wall meeting interior divider) -> protruding top nub!
            base.alpha_composite(tenon_t_south, (px + 3, y_top))
        elif sn and not ss and sw and se:
            # T-North junction (south wall / 1-tile partition meeting vertical divider) -> protruding bottom nub!
            base.alpha_composite(tenon_t_north, (px + 3, y_bot))
        else:
            # 4-way cross junction
            base.alpha_composite(tenon_t_south, (px + 3, y_top if use_top_style else py + 1))

    # Step 5F (STEP 3): Grounded Wood Columns & Taller-Shaded Wall Footplates across ALL 6 Buildings!
    # Helper: paint a crisp Otterisk vertical grounded wood drop-column (shaded vertical face + footplate + taller 5px shadow!)
    WOOD_SHADE = (158, 117, 101, 255)
    WOOD_DEEP = (128, 87, 91, 255)
    WOOD_PLUM = (94, 68, 82, 255)

    def draw_grounded_drop_pillar(x_shaft: int, y_top: int, y_floor: int, *, wide_footplate: bool = True) -> None:
        """Draw a vertical grounded wooden beam dropping from y_top down to y_floor with flush Otterisk plinth!"""
        # 1. Crisp 6px vertical shaded wood column (terminates cleanly inside plinth -> ZERO dark stub below!)
        shaft_bot = y_floor - 3 if wide_footplate else y_floor - 5
        if shaft_bot > y_top:
            bd.rectangle([x_shaft, y_top, x_shaft + 5, shaft_bot], fill=WOOD_SHADE, outline=(47, 59, 61, 255))
            # Top 2px slightly brighter bevel where vertical face turns downward, darker towards base!
            if y_floor - y_top >= 8:
                bd.rectangle([x_shaft + 1, y_top + 1, x_shaft + 4, y_top + 2], fill=(176, 136, 108, 255))
            # Taller bottom vertical drop-face shading right above footplate
            sh_top = max(y_top + 2, y_floor - 11)
            if shaft_bot - 1 >= sh_top:
                bd.rectangle([x_shaft + 1, sh_top, x_shaft + 4, shaft_bot - 1], fill=WOOD_SHADE)
                bd.line([(x_shaft + 1, shaft_bot - 1), (x_shaft + 4, shaft_bot - 1)], fill=WOOD_DEEP)
        # 2. Symmetrical grounded wood plinth base (aligned flush/1px proud of wall baseboard y_floor-5..y_floor-1!)
        if wide_footplate:
            # Soft 2-tier floor cast shadow strictly below footplate bottom (y_floor+1..y_floor+3)
            alpha_rect(base, x_shaft - 2, y_floor + 1, x_shaft + 7, y_floor + 2, (34, 24, 22, 74))
            alpha_rect(base, x_shaft - 2, y_floor + 3, x_shaft + 7, y_floor + 3, (34, 24, 22, 36))
            # Paste wall_footplate at y_floor - 9: tan highlight at y_floor-3, mid brown y_floor-2..y_floor-1, plum at y_floor!
            base.alpha_composite(wall_footplate, (x_shaft - 2, y_floor - 9))
            # Smoothly blend vertical shaft face straight down into footplate collar crease (y_floor - 4)
            ext_y0 = max(y_top + 1, y_floor - 12)
            ext_y1 = y_floor - 4
            if ext_y1 >= ext_y0:
                bd.rectangle([x_shaft + 1, ext_y0, x_shaft + 4, ext_y1], fill=WOOD_SHADE)
                bd.line([(x_shaft + 1, ext_y1), (x_shaft + 4, ext_y1)], fill=WOOD_DEEP)
        else:
            # Compact 6px flush door-jamb footing matching wall baseboard row-for-row (y_floor-5..y_floor-1)!
            alpha_rect(base, x_shaft, y_floor, x_shaft + 5, y_floor + 1, (34, 24, 22, 68))
            alpha_rect(base, x_shaft, y_floor + 2, x_shaft + 5, y_floor + 2, (34, 24, 22, 34))
            bd.rectangle([x_shaft, y_floor - 5, x_shaft + 5, y_floor - 1], fill=WOOD_SHADE, outline=(47, 59, 61, 255))
            bd.line([(x_shaft + 1, y_floor - 5), (x_shaft + 4, y_floor - 5)], fill=WOOD_PLUM)
            bd.line([(x_shaft + 1, y_floor - 4), (x_shaft + 4, y_floor - 4)], fill=(186, 146, 115, 255))
            bd.line([(x_shaft + 1, y_floor - 3), (x_shaft + 4, y_floor - 3)], fill=WOOD_SHADE)
            bd.line([(x_shaft + 1, y_floor - 2), (x_shaft + 4, y_floor - 2)], fill=WOOD_SHADE)
            bd.line([(x_shaft + 1, y_floor - 1), (x_shaft + 4, y_floor - 1)], fill=WOOD_PLUM)

    # Helper: draw high-contrast Otterisk flush horizontal fold-joint (explicit light->shadow turn at red line!)
    # Crisp 5-row vertical bevel transition: bright ridge -> plum upper crease -> shaded bevel -> #2f3b3d fold -> deep shadow!
    def draw_flush_turn_joint(x_shaft: int, y_seam: int) -> None:
        bd.rectangle([x_shaft, y_seam - 3, x_shaft + 5, y_seam + 1], fill=WOOD_SHADE, outline=(47, 59, 61, 255))
        bd.line([(x_shaft + 1, y_seam - 3), (x_shaft + 4, y_seam - 3)], fill=(208, 170, 134, 255))  # Bright sunlit top lip!
        bd.line([(x_shaft + 1, y_seam - 2), (x_shaft + 4, y_seam - 2)], fill=WOOD_PLUM)             # Crisp dark bevel crease at red line!
        bd.line([(x_shaft + 1, y_seam - 1), (x_shaft + 4, y_seam - 1)], fill=WOOD_SHADE)            # Mid-shaded turn bevel
        bd.line([(x_shaft, y_seam), (x_shaft + 5, y_seam)], fill=(47, 59, 61, 255))                 # Bold #2f3b3d horizontal fold!
        bd.line([(x_shaft + 1, y_seam + 1), (x_shaft + 4, y_seam + 1)], fill=WOOD_PLUM)             # Deep under-fold shadow!

    # 3A. ALL vertical wall landings (footplates):
    #     Unified 23px drop shaft (IDENTICAL height to 2-tile wall corners like Dorm Atrium right circle!)
    #     + exact Otterisk flush horizontal fold-joint at y_floor - 23 (media_1797574131915_c6745df9.png)!
    for fx, fy in footplates:
        px, py = fx * NAT_TILE, fy * NAT_TILE
        y_floor = py + 16
        y_seam = y_floor - 23  # Exact 23px drop height matching 2-tile corner drop pillars!
        # Draw full 23px shaded vertical drop pillar + wider grounded footplate + 2-tier cast shadow!
        draw_grounded_drop_pillar(px + 5, y_seam + 1, y_floor, wide_footplate=True)
        # Stamp clean flush horizontal fold-joint right at y_seam (zero protruding side ears!)
        draw_flush_turn_joint(px + 5, y_seam)

    # 3B. Concave 2-tile north-wall step-down corners (e.g. Dorm Atrium (67,18..19), Auditorium NW (34,10..11) & NE (49,10..11)):
    #     Trim the 5px protruding wallpaper/baseboard sliver on the open-room side cleanly back to the floor,
    #     then drop ONE clean centered grounded vertical wooden column straight down to the floor!
    for y in range(1, HEIGHT - 1):
        for x in range(WIDTH):
            if is_north_top[y][x] and is_wallpaper_only[y + 1][x] and is_skel[y - 1][x]:
                px, py = x * NAT_TILE, y * NAT_TILE
                open_w = x > 0 and not _is_building_wall(x - 1, y)
                open_e = x + 1 < WIDTH and not _is_building_wall(x + 1, y)
                if open_w:
                    # Trim excess left 5px wallpaper sliver (px+0..5) cleanly back to adjacent indoor floor!
                    fl_top = _floor_for_tile(x - 1, y)
                    fl_bot = _floor_for_tile(x - 1, y + 1)
                    base.alpha_composite(fl_top.crop((0, 0, 5, 16)), (px, py))
                    base.alpha_composite(fl_bot.crop((0, 0, 5, 16)), (px, py + 16))
                    # Re-stamp the upper corner tenon cleanly so left protruding nub sits cleanly over the floor!
                    if is_skel[y][x + 1]:
                        base.alpha_composite(tenon_bl, (px + 3, py - 1))
                if open_e:
                    # Trim excess right 5px wallpaper sliver (px+11..16) cleanly back to adjacent indoor floor!
                    fl_top = _floor_for_tile(x + 1, y)
                    fl_bot = _floor_for_tile(x + 1, y + 1)
                    base.alpha_composite(fl_top.crop((11, 0, 16, 16)), (px + 11, py))
                    base.alpha_composite(fl_bot.crop((11, 0, 16, 16)), (px + 11, py + 16))
                    if is_skel[y][x - 1]:
                        base.alpha_composite(tenon_br, (px + 3, py - 1))
                draw_grounded_drop_pillar(px + 5, py + 9, (y + 2) * NAT_TILE, wide_footplate=True)

    # 3C. ALL 2-tile north-wall doorway jambs (Dorm 201/202/Washroom, Xuetang north door, Zhaolan north door):
    #     Skip tiles already handled by 3B (concave step-down corners with vertical beam above -> ZERO duplicate pillars!).
    for y in range(HEIGHT - 1):
        for x in range(WIDTH):
            if is_north_top[y][x] and is_wallpaper_only[y + 1][x] and not (y > 0 and is_skel[y - 1][x]):
                px, py = x * NAT_TILE, y * NAT_TILE
                if x > 0 and not _is_building_wall(x - 1, y) and not _is_building_wall(x - 1, y + 1):
                    draw_grounded_drop_pillar(px, py + 8, (y + 2) * NAT_TILE, wide_footplate=False)
                    draw_flush_turn_joint(px, py + 8)
                if x + 1 < WIDTH and not _is_building_wall(x + 1, y) and not _is_building_wall(x + 1, y + 1):
                    draw_grounded_drop_pillar(px + 10, py + 8, (y + 2) * NAT_TILE, wide_footplate=False)
                    draw_flush_turn_joint(px + 10, py + 8)

    # 3D. ALL 1-tile horizontal interior partition corners, T-junctions & doorway ends (Dorm y=9, Zhaolan y=47!):
    #     Extended cleanly down to y_floor = py + 24 (full 16px stately vertical drop shaft matching 2-tile walls!)
    for y in range(HEIGHT - 1):
        for x in range(WIDTH):
            if not is_skel[y][x]:
                continue
            px, py = x * NAT_TILE, y * NAT_TILE
            sn = y > 0 and is_skel[y - 1][x]
            ss = y + 1 < HEIGHT and is_skel[y + 1][x]
            sw = x > 0 and is_skel[y][x - 1]
            se = x + 1 < WIDTH and is_skel[y][x + 1]
            part_l = x > 0 and is_1tile_part[y][x - 1]
            part_r = x + 1 < WIDTH and is_1tile_part[y][x + 1]
            if sn and not ss and (is_1tile_part[y][x] or part_l or part_r):
                # Vertical wall ending at a 1-tile partition (e.g. Dorm (55,9), (64,9), (73,9)): full 16px drop column + plinth!
                draw_grounded_drop_pillar(px + 5, py + 8, py + 24, wide_footplate=True)
                # Re-stamp crisp upper corner/T tenon at py - 1 cleanly above the extended vertical drop column!
                if not sw and se:
                    base.alpha_composite(tenon_bl, (px + 3, py - 1))
                elif sw and not se:
                    base.alpha_composite(tenon_br, (px + 3, py - 1))
                elif sw and se:
                    base.alpha_composite(tenon_t_north, (px + 3, py - 1))
                else:
                    draw_flush_turn_joint(px + 5, py + 8)
            elif is_1tile_part[y][x] and not sn and not ss:
                # Exposed doorway end of a 1-tile horizontal partition -> full 16px drop jamb down to py + 24!
                if not sw:
                    draw_grounded_drop_pillar(px, py + 8, py + 24, wide_footplate=False)
                    draw_flush_turn_joint(px, py + 8)
                if not se:
                    draw_grounded_drop_pillar(px + 10, py + 8, py + 24, wide_footplate=False)
                    draw_flush_turn_joint(px + 10, py + 8)

    def paste_prop(
        key: str,
        tx: float,
        ty: float,
        *,
        target: Image.Image = base,
        tint: tuple[int, int, int] | None = None,
        flip_x: bool = False,
    ) -> None:
        """Paste verified zero-clipping Otterisk prop cleanly (ZERO artificial floating oval shadows!)."""
        if key.startswith(("chair_", "bed_", "sofa_", "stool_")):
            raise ValueError(f"{key} must be placed through a furniture slot")
        im = crop_spec(props_d[key])
        if key in ("food_round_1", "food_long_1", "table_big_round"):
            im = im.resize((46, 32), Image.Resampling.NEAREST)
        if flip_x:
            im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if tint is not None:
            im = tint_image(im, tint)
        px = int(round(tx * NAT_TILE))
        py = int(round(ty * NAT_TILE))
        if motion is not None and key in ("fireplace_lit","gramophone","grandfather_clock_med","grandfather_clock_tall"):
            motion.append((key,0,px,py,im))
        else:
            target.alpha_composite(im, (px, py))
        if prop_records is not None:
            prop_records.append((key, (px, py), im))

    def paste_out(key: str, tx: float, ty: float, *, target: Image.Image = base) -> None:
        im = crop_spec(out_d[key])
        target.alpha_composite(im, (int(round(tx * NAT_TILE)), int(round(ty * NAT_TILE))))

    # ------------------------------------------------------------------
    # Pass 6: Windows, Official Otterisk Door Portals & Wall Fixtures (100% INSIDE 2-Tile Walls!)
    # ------------------------------------------------------------------
    # Official Otterisk open doorway portal headers on 2-tile north-wall doorways (matching smooth_h_top beam!)
    for dx, dy in [(11, 42), (69, 42), (59, 12), (70, 12), (77, 12)]:
        base.alpha_composite(smooth_h_top, (dx * NAT_TILE, dy * NAT_TILE))

    # Old Library north wall (Hall y=2..3, Stepped Carrel y=4..5)
    for wx in (6, 11, 16):
        paste_prop("window_arch_tall", wx, 2.55)
    paste_prop("window_arch_tall", 23.0, 4.55)
    paste_prop("calendar_1", 25.0, 4.55)

    # Grand Auditorium north wall (center y=8..9, stepped side wings y=10..11; W wing is clean brick fireplace hearth!)
    paste_prop("window_arch_tall_2", 50.0, 10.55)
    paste_prop("banner_crimson", 35.8, 8.55)
    paste_prop("banner_gold", 38.0, 8.55)
    paste_prop("banner_gold", 45.0, 8.55)
    paste_prop("banner_crimson", 47.2, 8.55)

    # Zijing Student Dormitory north walls (y=1..2, y=12..13, y=18..19)
    for wx in (58.0, 61.0, 67.0, 70.0, 78.0):
        paste_prop("window_rect_tall", wx, 1.35)
    paste_prop("calendar_2", 75.0, 1.55)
    paste_prop("painting_1", 66.0, 1.65)
    paste_prop("painting_2", 57.0, 12.60)
    paste_prop("painting_1", 68.2, 12.60)
    paste_prop("calendar_1", 71.1, 12.55)
    # Washroom mirrors: 100% INSIDE wall y=12..13!
    paste_prop("mirror_tall", 74.4, 12.50)
    paste_prop("towel_rack", 75.6, 12.90)
    paste_prop("towel_rack", 78.2, 12.90)
    paste_prop("mirror_tall", 79.4, 12.50)
    # South Wing 2-tile wall (y=18..19)
    paste_prop("quest_board_a", 58.2, 18.40)
    paste_prop("calendar_2", 61.0, 18.55)
    paste_prop("quest_board_b", 68.2, 18.40)  # Flush on Lobby north wall!
    paste_prop("painting_wide", 70.4, 18.60)
    paste_prop("wall_shelf_h", 75.4, 18.70)
    paste_prop("painting_2", 78.2, 18.60)

    # Zijing Canteen (y=28..29) & Stepped Coffee Annex (y=29..30) north walls!
    paste_prop("wall_shelf_h", 58.6, 28.60)
    paste_prop("painting_1", 61.4, 28.60)
    paste_prop("window_wide", 63.8, 28.35)
    paste_prop("wall_shelf_h", 66.6, 28.60)
    paste_prop("calendar_1", 69.8, 28.55)
    paste_prop("chalkboard_notes", 73.1, 29.58)
    paste_prop("window_arch_tall", 75.2, 29.55)
    paste_prop("wall_shelf_h", 77.2, 29.62)
    paste_prop("coffee_cup_1", 77.4, 29.42)
    paste_prop("coffee_cup_2", 78.1, 29.42)
    paste_prop("coffee_pot_1", 78.7, 29.32)

    # Tsinghua Xuetang Classroom (y=42..43) & Stepped Seminar Wing (y=43..44) north walls!
    paste_prop("quest_board_a", 58.1, 42.40)
    paste_prop("chalkboard_eq", 62.0, 42.60)
    paste_prop("chalkboard_notes", 64.2, 42.60)
    paste_prop("calendar_2", 66.8, 42.55)
    paste_prop("window_rect_tall", 74.0, 43.35)
    paste_prop("painting_wide", 75.4, 43.62)
    paste_prop("window_rect_tall", 77.9, 43.35)

    # Zhaolan Courtyard Stepped Prof Wings (y=43..44): ensuite compact mirrors, clear towel racks & windows!
    paste_prop("mirror_compact", 3.15, 43.72)
    paste_prop("towel_rack", 4.05, 43.92)
    paste_prop("painting_1", 6.0, 43.60)
    paste_prop("window_arch_tall", 7.0, 43.52)    # 100% clear of shelf at x=8!
    paste_prop("window_arch_tall", 15.0, 43.52)   # 100% clear of shelf at x=14!
    paste_prop("painting_2", 16.0, 43.60)
    paste_prop("towel_rack", 17.85, 43.92)        # 100% inside east ensuite wall (clear of x=17 beam!)
    paste_prop("mirror_compact", 18.85, 43.72)

    # ------------------------------------------------------------------
    # Pass 7: Complete Unclipped Carpets & Entrance Doormats!
    # ------------------------------------------------------------------
    for cy in (11.0, 12.2, 13.4, 14.6, 15.8):
        paste_prop("carpet_med_v", 41.0, cy, tint=(178, 56, 62))
        paste_prop("carpet_med_v", 42.0, cy, tint=(178, 56, 62))
    paste_prop("carpet_large", 4.2, 13.8, tint=(164, 112, 68))
    paste_prop("carpet_med_v", 22.8, 8.6, tint=(86, 128, 142))
    paste_prop("carpet_doormat", 11.1, 17.0, tint=(182, 64, 68))
    paste_prop("carpet_doormat", 12.0, 17.0, tint=(182, 64, 68))
    paste_prop("carpet_large", 58.6, 4.6, tint=(96, 144, 136))
    paste_prop("carpet_large", 67.6, 4.6, tint=(178, 142, 76))
    paste_prop("carpet_large", 75.8, 4.6, tint=(138, 104, 158))
    paste_prop("carpet_med_h", 58.0, 14.8, tint=(156, 86, 76))
    paste_prop("carpet_med_h", 69.2, 14.8, tint=(92, 134, 168))
    paste_prop("carpet_med_h", 76.2, 21.4, tint=(124, 164, 98))
    paste_prop("carpet_med_h", 58.2, 21.6, tint=(182, 132, 76))
    paste_prop("carpet_large", 66.8, 21.0, tint=(112, 152, 124))
    paste_prop("carpet_doormat", 67.2, 24.0, tint=(186, 66, 68))
    paste_prop("carpet_doormat", 68.1, 24.0, tint=(186, 66, 68))
    paste_prop("carpet_large", 74.6, 34.4, tint=(168, 118, 74))
    paste_prop("carpet_doormat", 64.2, 38.0, tint=(186, 66, 68))
    paste_prop("carpet_doormat", 76.0, 38.0, tint=(164, 96, 62))
    paste_prop("carpet_med_h", 63.1, 44.8, tint=(152, 112, 78))
    paste_prop("carpet_large", 74.6, 46.2, tint=(104, 136, 156))
    paste_prop("carpet_large", 5.75, 48.10, tint=(154, 72, 68))   # Symmetrical & 100% clear of ensuite partition x=5!
    paste_prop("carpet_large", 14.25, 48.10, tint=(74, 108, 146)) # Symmetrical & 100% clear of ensuite partition x=17!
    paste_prop("carpet_doormat", 11.1, 44.1, tint=(178, 66, 66))

    # ------------------------------------------------------------------
    # Pass 8: 2-Level Old Library with Clear Guardrails & Stair Shadows + Zero-Clip Furniture!
    # ------------------------------------------------------------------
    # --- ① Old Library 2-Level Architecture ---
    paste_prop("bookshelf_tall_a", 3.1, 2.95)
    paste_prop("bookshelf_small_b", 8.0, 2.98)
    paste_prop("bookshelf_tall_a", 13.0, 2.95)
    paste_prop("bookshelf_small_b", 17.8, 2.98)
    tables = map_gen.TABLE_CENTERS
    for cx, cy in tables["old-lib-desks"][:2]:
        paste_prop("table_long_3", cx - 1, cy)
        paste_prop("open_book_1", cx - .7, cy - .05)
        paste_prop("book_stack_1", cx + .3, cy)

    # 2-Level Mezzanine: ZERO-MARGIN wall-flush perspective-intruding twin stairs (x=3..5 & x=17..19) + continuous 2F guardrail (x=6..16)!
    # Exact opaque bounds measured in Multilevel.png: x=132..172 (w=40), y=10..35 (h=25 solid treads, 4px/tread!)
    stair_opaque = multi_im.crop((132, 10, 172, 35))   # 40x25 solid opaque staircase + crisp side rails (ZERO empty margin!)
    rail_mid = multi_im.crop((32, 0, 48, 16))
    ledge_mid = multi_im.crop((32, 32, 48, 48))

    # Build exact 53x41 SOLID staircase (zero horizontal gap, zero bottom 2F strip!):
    # - Exact 53px width: left opening x=43..96 (west wall beam 43 -> 2F guardrail 96), right opening x=272..325 (guardrail 272 -> east beam 325)!
    # - Exact 41px height: top lip at y=135 (intruding 7px UPWARD above 2F guardrail y=142 into 2F wood planks!)
    #   down to y=176 (landing 0.0px FLUSH directly onto darker 1F floor at y=176!)
    stair_w53 = Image.new("RGBA", (53, 25), (0, 0, 0, 0))
    stair_w53.alpha_composite(stair_opaque.crop((0, 0, 20, 25)), (0, 0))
    stair_w53.alpha_composite(stair_opaque.crop((14, 0, 27, 25)), (20, 0))
    stair_w53.alpha_composite(stair_opaque.crop((20, 0, 40, 25)), (33, 0))

    tread_4px = stair_w53.crop((0, 1, 53, 5))          # One crisp 4px Otterisk step tread + side rail!
    stair_full = Image.new("RGBA", (53, 41), (0, 0, 0, 0))
    stair_full.alpha_composite(stair_w53.crop((0, 0, 53, 1)), (0, 0))   # 1px top beveled lip
    for ti in range(4):
        stair_full.alpha_composite(tread_4px, (0, 1 + ti * 4))          # 4 extra top treads (16px) intruding smoothly into 2F!
    stair_full.alpha_composite(stair_w53.crop((0, 1, 53, 25)), (0, 17)) # Original 6 lower treads ending flush at y=41 -> canvas y=176!

    # Draw continuous elevated 2F wooden mezzanine drop-wall + guardrail across x=6..16 (meets stair rails 0.0px flush!)
    for rx in range(6, 17):
        base.alpha_composite(t_walls_tall["warm_wood_dark"].crop((0, 12, 16, 32)), (rx * NAT_TILE, 10 * NAT_TILE - 4))
        base.alpha_composite(rail_mid, (rx * NAT_TILE, 9 * NAT_TILE - 2))
        base.alpha_composite(ledge_mid, (rx * NAT_TILE, 10 * NAT_TILE))
        bd.line([(rx * NAT_TILE, 11 * NAT_TILE - 1), (rx * NAT_TILE + 15, 11 * NAT_TILE - 1)], fill=(47, 59, 61, 240))

    # Crisp 2-tier warm drop shadow strictly below the elevated 2F mezzanine wall onto the lower 1F floor (y=11)!
    alpha_rect(base, 6 * NAT_TILE, 11 * NAT_TILE, 17 * NAT_TILE - 1, 11 * NAT_TILE + 5, (32, 22, 18, 86))
    alpha_rect(base, 6 * NAT_TILE, 11 * NAT_TILE + 6, 17 * NAT_TILE - 1, 11 * NAT_TILE + 9, (32, 22, 18, 42))

    # Composite Wall-Flush, Perspective-Intruding Left (x=43..96) & Right (x=272..325) Staircases!
    # Left stair: 0.0px flush to west wall beam (43) & 2F guardrail (96), 0.0px flush to 1F floor (176)!
    alpha_rect(base, 43, 176, 95, 179, (32, 22, 18, 66))     # 1F landing step shadow strictly on 1F floor!
    alpha_rect(base, 96, 142, 99, 175, (32, 22, 18, 48))     # Right inner rail shadow strictly <= guardrail height!
    base.alpha_composite(stair_full, (43, 135))

    # Right stair: 0.0px flush to 2F guardrail (272) & east divider beam (325), 0.0px flush to 1F floor (176)!
    alpha_rect(base, 272, 176, 324, 179, (32, 22, 18, 66))   # 1F landing step shadow strictly on 1F floor!
    alpha_rect(base, 268, 142, 271, 175, (32, 22, 18, 48))   # Left inner rail shadow strictly <= guardrail height!
    base.alpha_composite(stair_full, (272, 135))

    # Tuck 2 low bookcases cleanly against the solid 2F mezzanine drop wall (x=7.2 & x=13.8, Otterisk library ref!)
    paste_prop("bookshelf_small_b", 7.2, 9.15)
    paste_prop("bookshelf_small_a", 13.8, 9.15)
    paste_prop("open_book_2", 7.5, 9.0)
    paste_prop("book_stack_2", 14.1, 9.0)

    # 1F Reading Hall
    for cx, ty in tables["old-lib-desks"][2:]:
        tx = cx - 1
        paste_prop("table_long_3", tx, ty)
        paste_prop("open_book_1", tx + 0.25, ty - 0.05)
        paste_prop("ink_quill", tx + 1.35, ty - 0.1)
    paste_prop("grandfather_clock_tall", 3.2, 13.1)
    paste_prop("table_side", 5.2, 15.8)
    paste_prop("coffee_cup_1", 5.4, 15.8)
    paste_prop("plant_tall_1", 3.0, 15.4)
    paste_prop("plant_tall_2", 18.8, 15.4)

    # Stepped Quiet Carrel (y=6..17)
    paste_prop("bookshelf_small_a", 21.1, 5.0)
    variants = ("study_desk_books", "study_desk_scroll", "study_desk_lamp")
    for (cx, cy), dkey in zip(tables["old-lib-carrel-desks"], variants, strict=True):
        paste_prop(dkey, cx - .5, cy)
    paste_prop("bookshelf_small_b", 25.0, 8.6)
    paste_prop("plant_tall_3", 25.0, 15.2)

    # --- ② Grand Auditorium (shifted DOWN 1 tile: interior y=10..17, zero dome overlap or bottom clip!) ---
    paste_prop("table_long_3", 40.9, 10.0)
    paste_prop("podium_runner", 41.5, 10.1)
    paste_prop("open_book_1", 41.5, 9.95)
    paste_prop("plant_tall_1", 35.0, 9.4)
    paste_prop("plant_tall_1", 48.0, 9.4)
    paste_prop("fireplace_lit", 32.1, 10.8)
    paste_prop("plant_tall_2", 50.0, 15.2)

    # --- ③ Zijing Student Dormitory (x=56..80, y=3..24) ---
    for room in ("301", "302", "303"):
        cx, cy = tables[f"dorm-{room}-desk"][0]
        paste_prop("table_small", cx - .5, cy)
        paste_prop("open_book_2" if room == "302" else "open_book_1", cx - .2, cy - .05)
        if room != "303":
            paste_prop("coffee_cup_1" if room == "301" else "book_stack_1", cx + .7, cy)
    paste_prop("plant_small_1", 61.5, 3.0)

    paste_prop("plant_small_1", 70.5, 3.0)

    paste_prop("plant_small_1", 78.2, 3.0)

    paste_prop("bookshelf_small_a", 60.8, 13.2)
    paste_prop("study_desk_books", 60.0, 16.0)
    paste_prop("plant_tall_2", 56.0, 16.0)

    paste_prop("study_desk_lamp", 68.0, 16.0)
    paste_prop("plant_small_1", 68.1, 14.0)

    paste_prop("bookshelf_small_b", 74.0, 19.2)
    paste_prop("study_desk_scroll", 75.0, 23.0)
    paste_prop("plant_flower_1", 78.2, 20.0)
    paste_prop("plant_tall_3", 74.0, 22.5)

    paste_prop("study_desk_books", 58.0, 23.8)
    paste_prop("plant_tall_1", 61.4, 22.6)

    # Zijing Shared Washroom (100% unclipped sinks, divider & tub — zero misaligned oval shadows!)
    paste_prop("sink_double", 74.1, 13.8)
    paste_prop("sink_double", 79.1, 13.8)
    paste_prop("bath_divider_2", 74.0, 15.6)
    paste_prop("bath_tub", 79.8, 15.3)

    # Zijing Dorm Lobby & Atrium
    paste_prop("table_side", 68.95, 21.0)
    paste_prop("coffee_cup_2", 69.1, 21.0)
    paste_prop("grandfather_clock_med", 64.1, 22.1)
    paste_prop("plant_tall_1", 64.0, 12.2)
    paste_prop("plant_tall_2", 66.0, 12.2)
    paste_prop("plant_tall_3", 71.8, 22.8)

    # --- ⑥ Zijing Canteen (100% UNCLIPPED Kitchen Stoves/Fridge/Tables!) & Stepped Coffee Corner ---
    paste_prop("kitchen_stove", 58.6, 29.0)
    paste_prop("kitchen_pot", 61.8, 30.0)
    paste_prop("kitchen_pot_2", 63.0, 30.1)
    paste_prop("kitchen_stove", 65.8, 29.0)
    paste_prop("kitchen_fridge", 70.1, 29.4)
    # Seamless Continuous Long Serving Counter (y=32, x=58..69)
    paste_prop("counter_left", 58.0, 32.0)
    for cx in range(59, 69):
        paste_prop("counter_mid", cx, 32.0)
    paste_prop("counter_right", 69.0, 32.0)
    paste_prop("plate_stack", 58.3, 31.85)
    paste_prop("food_soup", 59.6, 31.8)
    paste_prop("food_salad", 61.3, 31.8)
    paste_prop("food_bread", 63.1, 31.8)
    paste_prop("food_pie", 64.9, 31.8)
    paste_prop("food_cake", 66.7, 31.8)
    paste_prop("plate_1", 68.4, 31.95)
    # 100% Unclipped Feast Round & Banquet Long Tables + colorful stools!
    for key, (cx, cy) in zip(("food_round_1", "food_long_1"), tables["canteen-dining-tables"], strict=True):
        paste_prop(key, cx - .9375, cy - .5)
    paste_prop("plant_tall_1", 58.1, 36.8)
    paste_prop("plant_tall_2", 70.8, 36.8)

    # Stepped Coffee Corner Annex (y=31..38)
    paste_prop("coffee_barrel_beans", 73.9, 31.0)
    paste_prop("coffee_barrel", 73.1, 31.8)
    paste_prop("counter_left", 75.0, 32.0)
    paste_prop("counter_mid", 76.0, 32.0)
    paste_prop("counter_mid", 77.0, 32.0)
    paste_prop("counter_right", 78.0, 32.0)
    paste_prop("counter_v", 79.1, 32.0)
    paste_prop("coffee_pot_2", 75.2, 31.7)
    paste_prop("coffee_pot_3", 76.0, 31.7)
    paste_prop("coffee_mug_1", 76.9, 31.9)
    paste_prop("coffee_mug_2", 77.6, 31.9)
    paste_prop("food_cake", 78.4, 31.85)
    paste_prop("coffee_keg", 79.2, 33.0)
    paste_prop("table_side", 76.9, 35.9)
    paste_prop("coffee_cup_1", 77.0, 35.85)
    paste_prop("coffee_cup_2", 77.4, 36.1)
    paste_prop("table_side", 79.0, 36.8)
    paste_prop("gramophone", 79.0 - 3 / NAT_TILE, 36.6 - 11 / NAT_TILE)
    paste_prop("plant_flower_1", 73.2, 37.2)

    # --- ⑦ Tsinghua Xuetang (zero table oval shadows!) & Stepped Seminar Wing ---
    paste_prop("bookshelf_tall_a", 57.0, 43.4)
    paste_prop("table_small", 63.0, 44.0)
    paste_prop("podium_runner", 63.5, 44.05)
    paste_prop("open_book_1", 63.5, 43.95)
    for cx, ry in tables["xuetang-desks"]:
        dx = cx - .5
        paste_prop("table_small", dx, ry)
        paste_prop("open_book_2" if (dx + ry) % 2 == 0 else "book_stack_1", dx + 0.35, ry - 0.05)
    paste_prop("grandfather_clock_med", 70.9, 43.0)
    paste_prop("plant_tall_1", 57.1, 50.6)
    paste_prop("plant_tall_2", 70.8, 50.6)

    # Stepped Seminar Wing (x=73..79, y=45..52)
    paste_prop("bookshelf_small_a", 73.0, 44.3)
    paste_prop("bookshelf_small_b", 78.0, 44.3)
    cx, cy = tables["xuetang-seminar-table"][0]
    paste_prop("table_big_round", cx - .9375, cy - .5)
    paste_prop("open_book_1", 75.2, 47.0)
    paste_prop("open_book_2", 76.3, 47.4)
    paste_prop("coffee_cup_1", 75.7, 47.8)
    paste_prop("plant_tall_3", 73.1, 50.5)
    paste_prop("plant_flower_1", 78.6, 51.0)

    # --- ⑧ Zhaolan Courtyard Stepped Prof Wings (y=45..52) & Projecting Gatehouse (y=44..52) ---
    paste_prop("sink_compact", 3.1, 45.0)
    paste_prop("bookshelf_tall_a", 7.9, 44.3)
    paste_prop("study_desk_books", 6.0, 46.0)
    paste_prop("table_small", 6.0, 51.0)
    paste_prop("coffee_pot_1", 6.3, 50.8); paste_prop("coffee_cup_1", 7.1, 51.0)
    paste_prop("plant_tall_1", 8.0, 50.5)

    paste_prop("sink_compact", 19.0, 45.0)
    paste_prop("bookshelf_small_b", 14.0, 44.4)
    paste_prop("study_desk_scroll", 15.1, 46.0)
    paste_prop("grandfather_clock_med", 14.0, 50.1)
    paste_prop("table_side", 15.2, 51.0)
    paste_prop("coffee_cup_2", 15.4, 51.0)
    paste_prop("plant_tall_3", 16.6, 50.5)

    paste_prop("table_small", 10.6, 51.0)
    paste_prop("coffee_pot_2", 11.2, 50.8)
    paste_prop("plant_small_1", 10.0, 44.1)
    paste_prop("plant_small_1", 12.0, 44.1)

    # ------------------------------------------------------------------
    # Pass 9: Shape-Breaking Corner Fences, Stepped Garden Pockets, Benches, Bushes & Flowers!
    # ------------------------------------------------------------------
    # Open scenic wooden accent fences around Lotus Pond & stepped architectural garden corners!
    paste_out("fence_wood_h", 4.0, 21.1)
    paste_out("fence_wood_h", 21.5, 21.4)
    paste_out("fence_wood_h", 21.5, 38.2)
    paste_out("fence_wood_h", 5.2, 38.6)
    paste_out("fence_wood_v", 1.3, 26.2)
    # Corner accent wooden rails softening Great Lawn & stepped building gardens (破形!)
    paste_out("fence_wood_h", 3.5, 42.1)   # Zhaolan NW garden corner rail
    paste_out("fence_wood_h", 15.5, 42.1)  # Zhaolan NE garden corner rail
    paste_out("fence_wood_h", 74.5, 42.1)  # Xuetang stepped seminar garden rail
    paste_out("fence_wood_h", 74.5, 28.1)  # Canteen stepped coffee annex garden rail
    paste_out("fence_wood_h", 31.2, 8.8)   # Auditorium NW stepped alcove rail
    paste_out("fence_wood_h", 49.5, 8.8)   # Auditorium NE stepped alcove rail

    # Complete UNCLIPPED Otterisk stone balustrades flanking Great Lawn (stitched from exact Fence - stone.png row y=101..116!)
    st_f_l = crop_spec(out_d["fence_stone_l"])
    st_f_m = crop_spec(out_d["fence_stone_mid"])
    st_f_r = crop_spec(out_d["fence_stone_r"])
    stone_balustrade = Image.new("RGBA", (44, 15), (0, 0, 0, 0))
    stone_balustrade.alpha_composite(st_f_l, (0, 0))
    stone_balustrade.alpha_composite(st_f_m, (14, 0))
    stone_balustrade.alpha_composite(st_f_r, (30, 0))
    for fx in (32, 35, 45, 48):
        base.alpha_composite(stone_balustrade, (fx * NAT_TILE + 2, 22 * NAT_TILE))
        base.alpha_composite(stone_balustrade, (fx * NAT_TILE + 2, 38 * NAT_TILE))
    paste_prop("quest_board_b", 47.0, 23.4)
    for cx, cy in tables["plaza-benches"]:
        paste_prop("table_small", cx - .5, cy)
    paste_out("sign_post", 3.0, 28.0)
    draw_furniture(base, manifest, tile_dict, furniture_records)

    # Shape-breaking corner bushes & stepped building nook greenery (green + early-autumn alternating!)
    corner_bushes = [
        # Stepped building garden alcoves!
        (21, 2, bush_g1), (22, 2, bush_gf), (23, 3, bush_f1), (26, 3, bush_g2),
        (31, 8, bush_g1), (32, 8, bush_gf), (51, 8, bush_g2), (52, 8, bush_f1),
        (73, 28, bush_g1), (79, 28, bush_gf), (73, 42, bush_f1), (79, 42, bush_f2),
        (81, 45, bush_f1), (81, 49, bush_g1), (81, 52, bush_ff),
        (2, 42, bush_f1), (7, 42, bush_g1), (14, 42, bush_g2), (19, 42, bush_f2),
        # Great Lawn & Ginkgo transition bushes softening corners!
        (30, 38, bush_f1), (31, 39, bush_g1), (38, 39, bush_ff), (44, 39, bush_gf),
        (51, 39, bush_f2), (52, 38, bush_g2), (24, 39, bush_f1), (22, 42, bush_g1),
        (28, 42, bush_f2), (33, 42, bush_g2), (49, 42, bush_f1), (53, 42, bush_g1),
        (25, 53, bush_f1), (33, 53, bush_ff), (49, 53, bush_f2), (53, 53, bush_g1),
        (31, 22, bush_g2), (52, 22, bush_gf), (38, 26, bush_g1), (45, 26, bush_f1),
        (38, 33, bush_g2), (45, 33, bush_gf),
    ]
    for bx, by, bim in corner_bushes:
        if 0 <= bx < WIDTH and 0 <= by < HEIGHT and blueprint["collision"][by][bx] == 0 and ground[by][bx] in (map_gen.GID_GRASS_SPRING, map_gen.GID_GRASS_FALL):
            base.alpha_composite(bim, (bx * NAT_TILE + 2, by * NAT_TILE + 2))

    # Wildflowers across Great Lawn, stepped gardens & Ginkgo Promenade
    flowers = [crop_spec(s) for s in out_d["flowers"]]
    flower_coords = [
        (30, 24), (32, 26), (36, 25), (37, 28), (31, 34), (36, 36),
        (46, 23), (50, 25), (47, 33), (50, 36), (45, 35), (38, 34),
        (22, 44), (24, 49), (28, 45), (31, 49), (25, 52), (34, 49),
        (48, 45), (52, 49), (50, 52), (47, 49), (22, 3), (33, 8), (50, 8),
    ]
    for idx, (fx, fy) in enumerate(flower_coords):
        if blueprint["collision"][fy][fx] == 0 and ground[fy][fx] in (map_gen.GID_GRASS_SPRING, map_gen.GID_GRASS_FALL):
            if motion is not None:
                motion.append(("flower",idx%len(flowers),fx*NAT_TILE,fy*NAT_TILE,flowers[idx%len(flowers)]))
            else:
                base.alpha_composite(flowers[idx % len(flowers)], (fx * NAT_TILE, fy * NAT_TILE))

    # ------------------------------------------------------------------
    # Pass 10: 100% Unclipped, Zero-Float Complete Trees with Crisp Ground Shadows!
    # ------------------------------------------------------------------
    g_trees = [
        crop_spec(out_d["tree_spring_round"]),
        crop_spec(out_d["tree_summer_round"]),
        crop_spec(out_d["tree_spring_small"]),
        crop_spec(out_d["tree_summer_small"]),
    ]
    p_trees = [
        crop_spec(out_d["pine_spring_tall"]),
        crop_spec(out_d["pine_summer_tall"]),
        crop_spec(out_d["pine_spring_small"]),
        crop_spec(out_d["pine_summer_small"]),
        crop_spec(out_d["pine_fall_small"]),
    ]
    a_trees = [
        crop_spec(out_d["tree_ginkgo_gold"]),
        crop_spec(out_d["tree_ginkgo_small"]),
        crop_spec(out_d["pine_fall_tall"]),
        crop_spec(out_d["tree_summer_round"]),
    ]

    def place_tree(im: Image.Image, tx: int, ty: int) -> None:
        px = tx * NAT_TILE - (im.width - NAT_TILE) // 2
        py = ty * NAT_TILE - (im.height - NAT_TILE)
        px = max(2, min(WIDTH * NAT_TILE - im.width - 2, px))
        py = max(2, py)
        alpha_ellipse(base, tx * NAT_TILE - 1, ty * NAT_TILE + 10, tx * NAT_TILE + 17, ty * NAT_TILE + 16, (26, 36, 26, 74))
        split = int(im.height * 0.56)
        base.alpha_composite(im.crop((0, split, im.width, im.height)), (px, py + split))
        crown = im.crop((0, 0, im.width, split))
        if motion is not None and (tx,ty) in blueprint["ginkgo_trees"] and max(crown.size)<=64:
            motion.append(("crown",id(im),px,py,crown))
        else:
            fg.alpha_composite(crown,(px,py))

    all_trees: list[tuple[int, int, Image.Image]] = []
    for idx, (tx, ty) in enumerate(blueprint["green_trees"]):
        all_trees.append((ty, tx, g_trees[idx % len(g_trees)]))
    for idx, (tx, ty) in enumerate(blueprint["pine_trees"]):
        all_trees.append((ty, tx, p_trees[idx % len(p_trees)]))
    for idx, (tx, ty) in enumerate(blueprint["ginkgo_trees"]):
        all_trees.append((ty, tx, a_trees[idx % len(a_trees)]))
    for ty, tx, tim in sorted(all_trees, key=lambda t: (t[0], t[1])):
        place_tree(tim, tx, ty)

    base_2x = base.resize((WIDTH * OUT_TILE, HEIGHT * OUT_TILE), Image.Resampling.NEAREST)
    fg_2x = fg.resize((WIDTH * OUT_TILE, HEIGHT * OUT_TILE), Image.Resampling.NEAREST)
    water_strip = build_water_frames_strip(tile_dict)
    waterfall_strip = build_waterfall_frames_strip(tile_dict)
    return base_2x, fg_2x, water_strip, waterfall_strip


# ==============================================================================
# 3. Phase A Visual Gate High-Res Previews
# ==============================================================================

def compose_still_scene(blueprint, base_2x, fg_2x, water_strip, waterfall_strip):
    # Full live-equivalent composite: shimmering water + full-channel waterfall frame 0 + base + cel landmarks + fg
    full = Image.new("RGBA", (WIDTH * OUT_TILE, HEIGHT * OUT_TILE), (68, 148, 178, 255))
    water_f0 = water_strip.crop((0, 0, OUT_TILE, OUT_TILE))
    water_mask = blueprint["water_mask"]
    for y in range(HEIGHT):
        for x in range(WIDTH):
            if water_mask[y][x]:
                full.alpha_composite(water_f0, (x * OUT_TILE, y * OUT_TILE))
    full.alpha_composite(base_2x, (0, 0))
    # Composite frame 0 of the full-channel 4-frame waterfall at (x=7..8, y=21..24 -> 64x128 px)!
    wf_f0 = waterfall_strip.crop((0, 0, 64, 128))
    full.alpha_composite(wf_f0, (7 * OUT_TILE, 21 * OUT_TILE))

    for lm in blueprint["landmarks"]:
        lx, ly = lm["tile_x"] * OUT_TILE, lm["tile_y"] * OUT_TILE
        b_im = Image.open(LANDMARKS_DIR / Path(lm["base_url"]).name).convert("RGBA")
        full.alpha_composite(b_im, (lx, ly))
        if lm["foreground_url"]:
            f_im = Image.open(LANDMARKS_DIR / Path(lm["foreground_url"]).name).convert("RGBA")
            full.alpha_composite(f_im, (lx, ly))
    full.alpha_composite(fg_2x, (0, 0))

    return full


def menu_pond(full):
    # A stepped shoreline vignette around the pavilion, with the native
    # pond tiles underneath. Leave every edge outside the pavilion sprite.
    diorama = full.crop((8*32, 24*32, 21*32, 34*32))
    alpha = Image.new("L", diorama.size)
    pen = ImageDraw.Draw(alpha)
    for row, (left, right) in enumerate([
        (5,9),(4,10),(3,10),(2,11),(2,12),(1,12),(1,13),(0,13),(0,13),(1,12),
        (1,13),(0,13),(0,12),(1,12),(1,11),(2,11),(2,10),(3,10),(4,9),(5,8)
    ]):
        pen.rectangle((left*32,row*16,right*32-1,row*16+15),255)
    diorama.putalpha(alpha)
    return diorama


def render_phase_a_previews(preview_dir: Path) -> None:
    preview_dir.mkdir(parents=True, exist_ok=True)
    tile_dict = json.loads(DICT_PATH.read_text(encoding="utf-8"))
    manifest, _, blueprint = map_gen.build_tsinghua_grid_v1()
    base_2x, fg_2x, water_strip, waterfall_strip = compose_hana_tsinghua_layers(manifest, blueprint, tile_dict)

    full = compose_still_scene(blueprint, base_2x, fg_2x, water_strip, waterfall_strip)
    full_path = preview_dir / "tsinghua_full_preview.png"
    full.save(full_path)
    print(f"Wrote {full_path} ({full.size[0]}x{full.size[1]})")

    regions = [
        ("closeup_1_zijing_dorm.png", (54, 0, 83, 27), "紫荆学生宿舍楼"),
        ("closeup_2_zhaolan_gate.png", (1, 39, 57, 55), "照澜园 + 银杏大道 + 二分卡通二校门"),
        ("closeup_3_lotus_library.png", (1, 1, 29, 40), "双层复式老馆图书馆 + 荷塘全流道瀑布/二分荷塘亭"),
        ("closeup_4_auditorium_canteen_xuetang.png", (30, 0, 83, 55), "下移二分大礼堂 + 无截断食堂咖啡角 + 清华学堂"),
    ]
    for fname, (tx0, ty0, tx1, ty1), _ in regions:
        crop = full.crop((tx0 * OUT_TILE, ty0 * OUT_TILE, tx1 * OUT_TILE, ty1 * OUT_TILE))
        if crop.width < 1100:
            crop = crop.resize((crop.width * 2, crop.height * 2), Image.Resampling.NEAREST)
        crop.save(preview_dir / fname)
        print(f"Wrote {preview_dir / fname} ({crop.size[0]}x{crop.size[1]})")

    sample_keys = ["student-1", "student-2", "student-3", "student-7", "student-8", "student-4"]
    sheets = {k: compile_hana_character_sheet(k) for k in sample_keys}
    try:
        font_title = ImageFont.truetype("msyh.ttc", 20)
        font_sub = ImageFont.truetype("msyh.ttc", 15)
    except OSError:
        font_title = font_sub = ImageFont.load_default()

    cell_w, cell_h = 320 * 2 + 80, 160 * 2 + 78
    char_canvas = Image.new("RGBA", (cell_w * 2 + 40, cell_h * 3 + 90), (24, 28, 34, 255))
    cd = ImageDraw.Draw(char_canvas)
    cd.text(
        (24, 18),
        "Phase A v6 角色 4× 展开图（6 类差异化原型：2 儒雅教授 + 辅导员 + 长发本科生 + 棒球帽卫衣本科生 + 亮色针织帽卫衣围巾博士）",
        fill=(248, 232, 164, 255),
        font=font_title,
    )
    dir_labels = ["下 Down", "左 Left", "右 Right", "上 Up"]
    for idx, k in enumerate(sample_keys):
        col_i = idx % 2
        row_i = idx // 2
        ox = 24 + col_i * cell_w
        oy = 66 + row_i * cell_h
        rec = CHARACTER_RECIPES[k]
        if rec.get("professor_style"):
            tag = "学者眼镜西装教授"
        elif rec.get("student_style") == "varsity_cap":
            tag = "棒球帽卫衣双肩包运动本科生"
        elif rec.get("student_style") == "cozy_beanie":
            tag = "重做 · 亮色毛线帽围巾卫衣研博生（无眼镜）"
        else:
            tag = f"底模 {rec['tpl']}"
        cd.text((ox, oy), f"{rec['label']} ({k} · {tag})", fill=(228, 238, 242, 255), font=font_sub)
        sh = sheets[k]
        sh2 = sh.resize((sh.width * 2, sh.height * 2), Image.Resampling.NEAREST)
        cd.rectangle([ox + 68, oy + 28, ox + 68 + sh2.width + 8, oy + 28 + sh2.height + 8], fill=(42, 48, 56, 255), outline=(92, 108, 122, 255))
        char_canvas.alpha_composite(sh2, (ox + 72, oy + 32))
        for r_i, dl in enumerate(dir_labels):
            cd.text((ox, oy + 56 + r_i * 80), dl, fill=(176, 194, 206, 255), font=font_sub)
    char_path = preview_dir / "hana_sample_characters_4x.png"
    char_canvas.save(char_path)
    print(f"Wrote {char_path}")

    scenes = [
        ("① 2.5D 俯视二校门早秋大道（沈教授+陆教授+棒球帽李沐+王悦）", (36, 44, 48, 53), [("student-1", 41, 49, 0), ("student-2", 42, 49, 0), ("student-8", 41, 51, 3), ("student-7", 42, 51, 3)]),
        ("② 双层老馆 0缝贴墙楼梯 & 地板中线门洞（陈宇博士+李沐+周辅导员）", (2, 2, 23, 18), [("student-4", 4, 9, 0), ("student-8", 18, 9, 2), ("student-3", 10, 13, 0), ("student-7", 20, 12, 1)]),
        ("③ 荷塘满槽瀑布 + AI 2.5D 荷塘亭入亭遮挡（陆教授+王悦+李沐）", (4, 20, 21, 35), [("student-2", 5, 23, 2), ("student-7", 14, 30, 0), ("student-8", 13, 33, 3)]),
        ("④ 紫荆食堂长台 & 阶梯咖啡角（周辅导员+陈宇博士+棒球帽李沐）", (57, 28, 81, 40), [("student-3", 64, 33, 3), ("student-4", 77, 34, 3), ("student-8", 75, 35, 2)]),
    ]
    panels: list[tuple[str, Image.Image]] = []
    for title, (x0, y0, x1, y1), actors in scenes:
        panel = full.crop((x0 * OUT_TILE, y0 * OUT_TILE, x1 * OUT_TILE, y1 * OUT_TILE)).copy()
        pd = ImageDraw.Draw(panel, "RGBA")
        for skey, tx, ty, row_dir in actors:
            sp = sheets[skey].crop((0, row_dir * 40, 40, row_dir * 40 + 40))
            px = (tx - x0) * OUT_TILE + (OUT_TILE - 40) // 2
            py = (ty - y0) * OUT_TILE + OUT_TILE - 40
            sh_im = Image.new("RGBA", (22, 9), (0, 0, 0, 0))
            ImageDraw.Draw(sh_im).ellipse([0, 0, 21, 8], fill=(24, 20, 22, 95))
            panel.alpha_composite(sh_im, (px + 9, py + 31))
            panel.alpha_composite(sp, (px, py))
        panel.alpha_composite(fg_2x.crop((x0 * OUT_TILE, y0 * OUT_TILE, x1 * OUT_TILE, y1 * OUT_TILE)), (0, 0))
        for lm in blueprint["landmarks"]:
            if lm["foreground_url"]:
                lx, ly = (lm["tile_x"] - x0) * OUT_TILE, (lm["tile_y"] - y0) * OUT_TILE
                f_im = Image.open(LANDMARKS_DIR / Path(lm["foreground_url"]).name).convert("RGBA")
                if lx + f_im.width > 0 and ly + f_im.height > 0 and lx < panel.width and ly < panel.height:
                    panel.alpha_composite(f_im, (lx, ly))
        panel = panel.resize((panel.width * 2, panel.height * 2), Image.Resampling.NEAREST)
        panels.append((title, panel))

    w_top = max(panels[0][1].width, panels[2][1].width)
    w_bot = max(panels[1][1].width, panels[3][1].width)
    h_row0 = max(panels[0][1].height, panels[1][1].height)
    h_row1 = max(panels[2][1].height, panels[3][1].height)
    on_map = Image.new("RGBA", (w_top + w_bot + 72, h_row0 + h_row1 + 150), (24, 28, 34, 255))
    od = ImageDraw.Draw(on_map)
    od.text(
        (24, 16),
        "Phase A v6 角色踩在清华园实景地板叠加图（2× 放大 · 倾斜 2.5D 地标与曲线飞檐亭 / 全图落地木梁与加高阴影 / 6 类强区分角色）",
        fill=(248, 232, 164, 255),
        font=font_title,
    )
    coords = [
        (24, 58),
        (48 + w_top, 58),
        (24, 106 + h_row0),
        (48 + w_top, 106 + h_row0),
    ]
    for (title, pim), (cx, cy) in zip(panels, coords):
        od.text((cx, cy), title, fill=(228, 238, 242, 255), font=font_sub)
        on_map.alpha_composite(pim, (cx, cy + 26))
    on_map_path = preview_dir / "hana_characters_on_map_preview.png"
    on_map.save(on_map_path)
    print(f"Wrote {on_map_path} ({on_map.size[0]}x{on_map.size[1]})")


# ==============================================================================
# 4. Phase B Full Production External Skin Build (Gitignored frontend/public/skins/hana/)
# ==============================================================================

def build_full_external_skin() -> None:
    tile_dict = json.loads(DICT_PATH.read_text(encoding="utf-8"))
    manifest, _, blueprint = map_gen.build_tsinghua_grid_v1()
    from hana_motion import characters, scene_data, verify_layers
    motion, props, furniture = [], [], []
    still, still_fg, _, _ = compose_hana_tsinghua_layers(manifest, blueprint, tile_dict)
    base_2x, fg_2x, water_strip, waterfall_strip = compose_hana_tsinghua_layers(
        manifest, blueprint, tile_dict, furniture_records=furniture, prop_records=props, motion=motion)

    map_out = SKIN_OUT_DIR / "maps" / map_gen.MAP_ID
    sprites_out = SKIN_OUT_DIR / "sprites"
    map_out.mkdir(parents=True, exist_ok=True)
    sprites_out.mkdir(parents=True, exist_ok=True)

    still.save(map_out / "still.png")
    still_fg.save(map_out / "still-fg.png")
    root=f"/skins/hana/maps/{map_gen.MAP_ID}"
    bed_props = tile_dict["indoor"]["props"]
    extras = scene_data(
        manifest, blueprint, motion, props, load_hana_image, map_gen.bed_head, map_out,
        road_ids={map_gen.GID_PATH_COBBLE, map_gen.GID_PATH_AXIS},
        grass_ids={map_gen.GID_GRASS_SPRING, map_gen.GID_GRASS_FALL},
        furniture=furniture,
        bed_crop=lambda key: crop_spec(bed_props[key]),
    )
    verify_layers(still,still_fg,base_2x,fg_2x,extras["sceneObjects"],map_out)
    extras["lighting"]["url"] = root + "/light-masks.png"
    menu_pond(compose_still_scene(blueprint, still, still_fg, water_strip, waterfall_strip)).save(map_out / "pond.png")
    extras["pond"] = root + "/pond.png"
    extras.update(idle=characters(CHARACTER_RECIPES,compile_hana_character_sheet,map_out),
                  pose_url=root+"/poses.png",ambient=root+"/ambient.png",still=root+"/still.png",still_fg=root+"/still-fg.png")
    base_2x.save(map_out / "base.png")
    fg_2x.save(map_out / "foreground.png")
    water_strip.save(map_out / "water-frames.png")
    waterfall_strip.save(map_out / "waterfall-frames.png")

    sprite_urls: dict[str, str] = {}
    for key in CHARACTER_RECIPES:
        sh = compile_hana_character_sheet(key)
        sh.save(sprites_out / f"{key}.png")
        sprite_urls[key] = f"/skins/hana/sprites/{key}.png"

    skin_manifest = {
        "skin_id": "hana",
        "version": 5,
        "maps": {
            map_gen.MAP_ID: {
                **extras,
                "base_url": f"/skins/hana/maps/{map_gen.MAP_ID}/base.png",
                "foreground_url": f"/skins/hana/maps/{map_gen.MAP_ID}/foreground.png",
                "water_frames_url": f"/skins/hana/maps/{map_gen.MAP_ID}/water-frames.png",
                "water_frame_count": 8,
                "water_fps": 6,
                "water_tiles": [
                    [x, y]
                    for y in range(HEIGHT)
                    for x in range(WIDTH)
                    if blueprint["water_mask"][y][x] == 1
                ],
                "waterfall_frames_url": f"/skins/hana/maps/{map_gen.MAP_ID}/waterfall-frames.png",
                "waterfall_frame_count": 4,
                "waterfall_frame_width": 64,
                "waterfall_frame_height": 128,
                "waterfall_fps": 7,
                "waterfall_tile": [7, 21],
                "landmarks": blueprint["landmarks"],
            }
        },
        "sprites": {
            "frame_width": 40,
            "frame_height": 40,
            "columns": 8,
            "idle_column": 0,
            "fps": 10,
            "keys": sprite_urls,
        },
    }
    (SKIN_OUT_DIR / "skin.json").write_text(
        json.dumps(skin_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Built full external Hana skin v5 into {SKIN_OUT_DIR} ({len(sprite_urls)} sprites, map layers + full waterfall ready)")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--preview-only", action="store_true")
    parser.add_argument("--preview-dir", type=Path, default=Path("phase_a_preview"))
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()

    if args.preview_only:
        render_phase_a_previews(args.preview_dir)
    elif args.full:
        build_full_external_skin()
    else:
        parser.error("Specify --preview-only or --full")


if __name__ == "__main__":
    main()
