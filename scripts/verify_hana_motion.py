"""Local-only numerical checks on Hana v5 atlas frames and feathered light maps."""

import json
from pathlib import Path
from PIL import Image

root = Path(__file__).resolve().parents[1] / "frontend/public"
cfg = json.loads((root / "skins/hana/skin.json").read_text("utf8"))["maps"][
    "tsinghua-grid-v1"
]


def load(url):
    with Image.open(root / url.lstrip("/")) as im:
        return im.convert("RGBA")


def cell(atlas, size, index):
    x = index * size % atlas.width
    y = index * size // atlas.width * size
    return atlas.crop((x, y, x + size, y + size))


def check_seats():
    atlas = load(cfg["pose_url"])
    count = 0
    for key, base in cfg["idle"].items():
        for pose in (16, 48):
            for row in range(4):
                feet = set()
                for frame in range(4):
                    sprite = cell(atlas, 40, base + pose + row * 4 + frame)
                    alpha = sprite.getchannel("A").point(
                        lambda a: 255 if a >= 128 else 0
                    )
                    _, top, _, bottom = alpha.getbbox()
                    assert bottom == 40
                    for y in range(top, bottom):
                        assert alpha.crop((0, y, 40, y + 1)).getbbox(), (
                            key,
                            row,
                            frame,
                            y,
                        )
                    feet.add(sprite.crop((0, 34, 40, 40)).tobytes())
                    count += 1
                assert len(feet) == 1, (key, row)
    assert count == 832
    print("Continuous seated and napping silhouettes with fixed feet:", count)


def check_props():
    atlas = load(cfg["ambient"])
    for kind, n in (("gramophone", 8), ("fireplace_lit", 4)):
        obj = next(entry for entry in cfg["sceneObjects"] if entry["kind"] == kind)
        assert obj["count"] == n
        frames = [cell(atlas, 128, obj["offset"] + i) for i in range(n)]
        assert len({f.tobytes() for f in frames}) >= 3
        if kind == "fireplace_lit":
            for f in frames:
                f.paste((0, 0, 0, 0), (16, 50, 40, 68))
            assert len({f.tobytes() for f in frames}) == 1
        else:
            assert min(f.getbbox()[1] for f in frames) == 0
            assert max(f.getbbox()[3] for f in frames) == 54
        print(kind, n)


def check_scatter():
    lights = cfg["lighting"]
    atlas = load(lights["url"]).getchannel("A")
    masks = lights["masks"]
    assert masks.keys() == lights["rooms"].keys()
    for left, top, sy, w, h in masks.values():
        alpha = atlas.crop((0, sy, w, sy + h))
        assert len(alpha.getcolors()) > 100
        assert alpha.getextrema()[1] >= 175

    def intensity(room, x, y):
        left, top, sy, w, h = masks[room]
        dx, dy = int((x * 32 - left) / 4), int((y * 32 - top) / 4)
        assert 0 <= dx < w and 0 <= dy < h
        return atlas.getpixel((dx, sy + dy))

    # Top wall face of 201 and clearances through two actual doorway axes.
    assert intensity("dorm-grad-201", 57.5, 12.5) > 75
    for samples in (
        [intensity("dorm-grad-201", 59.5, 14 - i / 8) for i in range(33)],
        [intensity("dorm-counselor-101", 62 + i / 8, 22.5) for i in range(33)],
    ):
        assert samples[0] > 180 and samples[-1] < 20
        assert all(0 <= a - b <= 15 for a, b in zip(samples, samples[1:]))
    print("Wall and doorway falloff verified, masks:", len(masks))


def check_beds():
    atlas = load(cfg["pose_url"])
    # Measure all 26 characters' sleep pose (style=2 -> +32, row=0, 4 frames)
    sleep_boxes = []
    for key, base in cfg["idle"].items():
        for frame in range(4):
            sprite = cell(atlas, 40, base + 32 + frame)
            alpha = sprite.getchannel("A").point(lambda a: 255 if a >= 128 else 0)
            sleep_boxes.append((key, frame, alpha.getbbox()))
    beds = [
        (coord, item)
        for coord, item in cfg["poses"].items()
        if item.get("kind") == "bed"
    ]
    assert len(beds) == 18, len(beds)
    for coord, item in beds:
        sx, sy = item["sleep"]
        bl, bt, br, bb = item["bedBox"]
        sl, st, sr, sb = item["sleepBox"]
        dx, dy = item["head"]
        # Anchor must match the combined pillow+mattress center within 0.5px.
        assert abs(sx - (sl + sr) / 2) <= 0.5 and abs(sy - (st + sb) / 2) <= 0.5, (
            coord,
            item,
        )
        # Every character's core lying silhouette (origin 0.5, 0.60) must stay inside the bed frame.
        # Allow 2px for tallest decorative hair tufts beyond the outer headboard rim.
        for key, frame, (l, t, r, b) in sleep_boxes:
            ox, oy = 20.0, 24.0
            if dx == 0:
                wl, wt, wr, wb = sx + (l - ox), sy + (t - oy), sx + (r - ox), sy + (b - oy)
            elif dx == -1:
                # -90 deg CCW: (u, v) -> (v, -u)
                wl, wt, wr, wb = sx + (t - oy), sy - (r - ox), sx + (b - oy), sy - (l - ox)
            else:
                # +90 deg CW: (u, v) -> (-v, u)
                wl, wt, wr, wb = sx - (b - oy), sy + (l - ox), sx - (t - oy), sy + (r - ox)
            assert wl >= bl - 2 and wr <= br + 2 and wt >= bt - 2 and wb <= bb + 2, (
                coord,
                key,
                frame,
                (wl, wt, wr, wb),
                (bl, bt, br, bb),
            )
    print("Bed sleep anchors verified across all 18 beds x 26 characters:", len(beds))


if __name__ == "__main__":
    check_seats()
    check_beds()
    check_props()
    check_scatter()
