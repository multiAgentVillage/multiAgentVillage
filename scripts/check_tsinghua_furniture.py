"""Offline Stage 6.1 check. Reports numbers only, never exports licensed pixels."""
from __future__ import annotations

import argparse
from collections import Counter
from itertools import pairwise, permutations
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.domain.maps import load_map_manifest
from app.domain.movement import compress_tile_path, grid_astar

MAP_ID = "tsinghua-grid-v1"


def check_routes(manifest, full):
    slots = {(s.x, s.y): s for spot in manifest.spots for s in spot.slots}
    assert Counter(s.kind for s in slots.values()) == {
        "bed": 18, "chair": 76, "bench": 12, "sofa": 11,
        "auditorium_seat": 12, "free": 40, "standing": 90,
    }
    assert all(bool(s.facing) == s.endpoint_only for s in slots.values())
    pairs = permutations(slots, 2) if full else (((41, 30), p) for p in slots)
    count = 0
    for start, goal in pairs:
        path = grid_astar(manifest, start, goal)
        assert path and path[0] == start and path[-1] == goal, (start, goal)
        # Verify every crossed tile, including those removed by compression.
        corners = compress_tile_path(manifest, path)
        tiles = [manifest.pixel_to_tile(p["x"], p["y"]) for p in corners]
        expanded = [start]
        for (x, y), (u, v) in pairwise(tiles):
            assert (x == u) != (y == v)
            dx, dy = (u > x) - (u < x), (v > y) - (v < y)
            expanded.extend((x + i * dx, y + i * dy) for i in range(1, abs(u-x) + abs(v-y) + 1))
        assert expanded == path and all(manifest.is_walkable(*p) for p in path)
        assert manifest.furniture_tiles.isdisjoint(path[1:-1]), (start, goal, path)
        count += 1
    print(f"PASS {len(slots)} slots, {count} routes, 0 intermediate furniture tiles", flush=True)


def check_pixels(hana, manifest, blueprint):
    from PIL import Image

    out = hana.SKIN_OUT_DIR
    spec = json.loads(hana.DICT_PATH.read_text(encoding="utf8"))
    skin = json.loads((out / "skin.json").read_text(encoding="utf8"))
    assert skin["version"] == 4
    sprites = skin["sprites"]
    assert (sprites["frame_width"], sprites["frame_height"], sprites["columns"]) == (40, 40, 8)
    assert set(sprites["keys"]) == set(hana.CHARACTER_RECIPES)
    records, props = [], []
    layers = hana.compose_hana_tsinghua_layers(
        manifest, blueprint, spec, furniture_records=records, prop_records=props,
    )
    map_dir = out / "maps" / MAP_ID
    for name, expected in zip(("base", "foreground", "water-frames", "waterfall-frames"), layers, strict=True):
        with Image.open(map_dir / f"{name}.png") as actual:
            assert actual.size == expected.size and actual.tobytes() == expected.tobytes(), name
    base = layers[0]

    # Character coordinates are in world pixels. Bounding boxes exclude shadows.
    idle = []
    walk = 0
    for key in hana.CHARACTER_RECIPES:
        with Image.open(out / "sprites" / f"{key}.png") as sheet:
            assert sheet.size == (320, 160)
            assert sheet.tobytes() == hana.compile_hana_character_sheet(key).tobytes(), key
            alpha = sheet.getchannel("A").point(lambda a: 255 if a >= 128 else 0)
            for row in range(4):
                for col in range(8):
                    x, y = col * 40, row * 40
                    l, t, r, b = alpha.crop((x, y, x+40, y+40)).getbbox()
                    assert b == 40, (key, row, col, "feet")
                    if col == sprites["idle_column"]:
                        idle.append(((l+r)/2 - 20, (t+b)/2 - 33.6, (t+3*b)/4 - 33.6))
                    else:
                        walk += 1
    assert len(idle) == 26 * 4
    slots = {(s["x"], s["y"]): (spot["location_id"], s)
             for spot in manifest["spots"] for s in spot["slots"]}
    expected = {xy for xy, (_, s) in slots.items() if s["facing"]}
    seen = set()
    errors = []
    maxima = {}
    for key, (ox, oy), image in props:
        if key.startswith("carpet"):
            continue
        # These props have solid bases. Sample the foot, not overhanging pixels.
        if key.startswith(("grandfather_clock", "coffee_barrel", "table_", "study_desk", "food_round", "food_long")):
            x = (ox + image.width // 2) // 16
            y = (oy + image.height - 4) // 16
            if not manifest["collision_grid"][y][x]:
                errors.append((key, x, y, "unblocked footprint"))
        for x, y in slots:
            i, j = x*16+8-ox, y*16+8-oy
            if 0 <= i < image.width and 0 <= j < image.height and image.getpixel((i, j))[3] >= 128:
                errors.append((key, x, y, "occupied by prop"))
    for loc, key, members, (ox, oy), boxes, image in records:
        for xy, (_, other) in slots.items():
            i, j = xy[0]*16+8-ox, xy[1]*16+8-oy
            if other not in members and 0 <= i < image.width and 0 <= j < image.height:
                if image.getpixel((i, j))[3] >= 128:
                    errors.append((key, xy, "covered another slot"))
        for s, (l, t, r, b) in zip(members, boxes, strict=True):
            xy = s["x"], s["y"]
            assert xy not in seen and slots[xy] == (loc, s), (key, xy)
            seen.add(xy)
            # Check actual opaque cushion pixels survived the whole composition.
            pixels = [(i, j) for i in range(l, r) for j in range(t, b) if image.getpixel((i, j))[3] >= 128]
            if len(pixels) < .8 * (r-l)*(b-t) or any(
                image.getpixel((i, j)) != base.getpixel((2*(ox+i), 2*(oy+j))) for i, j in pixels
            ):
                errors.append((key, xy, "missing/overwritten use region"))
            kind = s["kind"]
            cx, cy = 2*ox+l+r, 2*oy+t+b
            tx, ty = xy[0]*32+16, xy[1]*32+16
            dx = max(abs(cx-tx-ref[0]) for ref in idle)
            dy = max(abs(cy-ty-ref[1 if kind == "bed" else 2]) for ref in idle)
            group = key[:5] if kind == "bed" else kind
            mx, my = maxima.get(group, (0, 0))
            maxima[group] = max(mx, dx), max(my, dy)
            ok = dx <= (3 if kind == "chair" else 5) and dy <= 5
            print(f"{loc} {kind} {xy} {s['facing']} grid=({tx},{ty}) use=({cx},{cy}) "
                  f"max=({dx:.1f},{dy:.1f}) {'OK' if ok else 'FAIL'}")
            if not ok:
                errors.append((key, xy, dx, dy))
    assert seen == expected, (expected-seen, seen-expected)
    for group, (dx, dy) in sorted(maxima.items()):
        print(f"{group}: max X={dx:.1f}px Y={dy:.1f}px")
    print(f"{len(seen)} uses, {len(idle)} idle + {walk} walk frames, {len(errors)} errors")
    if errors:
        raise ValueError(errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="run all ordered A* pairs")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT / "backend" / "scripts"))
    from generate_tsinghua_grid_v1 import build_tsinghua_grid_v1

    manifest, tiled, blueprint = build_tsinghua_grid_v1()
    for path, generated in (
        (ROOT / "backend/app/assets/maps" / MAP_ID / "manifest.json", manifest),
        (ROOT / "frontend/public/maps" / MAP_ID / "tiled.json", tiled),
    ):
        assert json.loads(path.read_text(encoding="utf8")) == generated, path
    hana_root = ROOT / "assets_external/hana_caraka"
    if all((hana_root / pack).is_dir() for pack in ("fantasy_interior", "base_character", "topdown_tileset")):
        import build_hana_skin as hana
        check_pixels(hana, manifest, blueprint)
    else:
        print("SKIP Hana geometry: licensed resources unavailable")
    check_routes(load_map_manifest(MAP_ID), args.full)


if __name__ == "__main__":
    main()
