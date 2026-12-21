"""Hana v5 private atlases. Coordinates in the manifest are world pixels."""

from PIL import Image, ImageChops, ImageDraw, ImageFilter
from itertools import groupby


def atlas(images, size, columns):
    out = Image.new(
        "RGBA", (columns * size, ((len(images) + columns - 1) // columns) * size)
    )
    for n, im in enumerate(images):
        assert max(im.size) <= size
        out.alpha_composite(im, (n % columns * size, n // columns * size))
    return out


def characters(recipes, compile_sheet, out):
    images, offsets = [], {}
    for key in recipes:
        sheet = compile_sheet(key, idle=True)
        offsets[key] = len(images)
        for pose in ("idle", "sit", "sleep", "nap"):
            for row in range(4):
                for frame in range(4):
                    # Native idle frames shift the legs. Bend one neutral frame for
                    # seated poses, keeping the feet and pelvis fixed through breathing.
                    x = 0 if pose in ("sit", "nap") else frame * 40
                    y = row * 40
                    source = sheet.crop((x, y, x + 40, y + 40))
                    if pose in ("sleep", "nap") and row != 3:
                        # Replace the vertical eye strokes with a closed one-pixel line.
                        # Native 20px templates have a two-pixel eye at y=11 +/- bob.
                        # Find the darkest two-pixel stroke next to the cheek, excluding hair.
                        for eye in (
                            (14, 24) if row == 0 else (12,) if row == 1 else (26,)
                        ):
                            cheek = eye + 2 if eye < 20 else eye - 2

                            def contrast(v):
                                return sum(source.getpixel((cheek, v))[:3]) - sum(
                                    source.getpixel((eye, v))[:3]
                                )

                            v = max(
                                range(20, 27, 2),
                                key=lambda y: contrast(y) + contrast(y + 2),
                            )
                            skin = max(
                                (
                                    source.getpixel((cheek, t))
                                    for t in (v, v + 2, v + 4)
                                ),
                                key=lambda p: sum(p),
                            )
                            if skin[3] and source.getpixel((eye, v + 2))[3]:
                                source.paste(skin, (eye, v, eye + 2, v + 4))
                                source.paste(
                                    (69, 47, 41, 255), (eye - 1, v + 2, eye + 3, v + 3)
                                )
                    if pose in ("sit", "nap"):
                        # One continuous silhouette. Keep head and eyes intact, shorten
                        # only the last ten pixels in native 2px steps, never shift halves.
                        seat = Image.new("RGBA", source.size)
                        rows = [*range(0, 30, 2), 30, 34, 38]
                        if frame == 1:
                            rows.insert(15, 30)
                        for dst, src in enumerate(rows, start=20 - len(rows)):
                            seat.paste(source.crop((0, src, 40, src + 2)), (0, dst * 2))
                        source = seat
                        assert source.getbbox()[3] == 40
                        if frame:
                            assert (
                                source.crop((0, 34, 40, 40)).tobytes()
                                == images[-1].crop((0, 34, 40, 40)).tobytes()
                            )
                    images.append(source)
    atlas(images, 40, 32).save(out / "poses.png")
    return offsets


def transfer_motion(original, frames):
    # Transfer only changing pixels, preserving the original form and first frame.
    ref = frames[0]
    palette = {}
    for src, dst in zip(ref.getdata(), original.getdata()):
        if src[3] and dst[3]:
            palette.setdefault(src, []).append(dst)
    lookup = {k: max(dict.fromkeys(v), key=v.count) for k, v in palette.items()}
    result = []
    for frame in frames:
        out = original.copy()
        for y in range(out.height):
            for x in range(out.width):
                p = frame.getpixel((x, y))
                if p != ref.getpixel((x, y)):
                    out.putpixel((x, y), lookup.get(p, p))
        result.append(out)
    return result


def verify_layers(still, still_fg, base, fg, entries, out):
    layers = [base.copy(), fg.copy()]
    with Image.open(out / "ambient.png") as sheet:
        for entry in entries:
            x, y = entry["offset"] % 12 * 128, entry["offset"] // 12 * 128
            first = sheet.crop((x, y, x + 128, y + 128))
            layers[int(entry["kind"] == "crown")].alpha_composite(
                first, (entry["x"], entry["y"])
            )
    for reconstructed, expected in zip(layers, (still, still_fg)):
        diff = ImageChops.difference(reconstructed, expected)
        if any(channel.getbbox() for channel in diff.split()):
            raise ValueError(
                "Hana animation first frame differs from static composition"
            )


def motion_frames(key, index, image, load):
    w, h = image.size
    if key in ("lily", "reed"):
        part = "Water Lily/water lily" if key == "lily" else "Water Plants/water plant"
        sheet = load(f"topdown_tileset/Props/{part} {index + 1}.png")
        assert sheet.size == (64, 48)
        row = 16 if index >= 4 else 0
        frames = [sheet.crop((x, row, x + 16, row + 16)) for x in range(0, 64, 16)]
        # Each file is one plant. The three rows are variants, never frames.
        # Keep the painted map palette while taking motion from a single row.
        assert len({f.tobytes() for f in frames}) == 4
        return transfer_motion(image, frames)
    path = "fantasy_interior/Props/Animated/"
    if key.startswith("grandfather_clock"):
        sheet = load(path + "grandfather clock.png")
        frames = [
            sheet.crop((x + 1, 1, x + 14, 31)).resize((w, h), Image.Resampling.NEAREST)
            for x in range(0, 128, 16)
        ]
        return transfer_motion(image, frames)
    if key == "gramophone":
        sheet = load(path + "turntable.png")
        frames = [sheet.crop((x, 0, x + 48, 48)) for x in range(0, 384, 48)]
        bounds = (14, 16, 32, 43)
        for frame in frames:
            x0, y0, x1, y1 = frame.getbbox()
            assert 14 <= x0 < x1 <= 32 and 16 <= y0 < y1 <= 43
        return [frame.crop(bounds) for frame in frames]
    if key == "fireplace_lit":
        # The combined sheet contains four different stoves. Only the lower
        # strip of the fourth individual sheet animates the selected hearth.
        sheet = load(path + "Fireplace/fireplace 4.png")
        frames = [sheet.crop((x + 2, 51, x + 30, 87)) for x in range(0, 128, 32)]
        for frame in frames:
            body = frame.copy()
            body.paste(image.crop((8, 25, 20, 34)), (8, 25))
            assert body.tobytes() == image.tobytes()
        return frames
    # Pin the base of flowers and crowns. Sway only their upper pixels.
    frames = []
    for dx in (0, 1, 0, -1):
        frame = image.copy()
        top = h // 2
        frame.paste((0, 0, 0, 0), (0, 0, w, top))
        frame.alpha_composite(image.crop((0, 0, w, top)), (dx, 0))
        frames.append(frame)
    return frames


def scene_data(
    manifest,
    blueprint,
    objects,
    props,
    load,
    bed_head,
    out,
    road_ids,
    grass_ids,
    furniture=None,
    bed_crop=None,
):
    images, entries, offsets = [], [], {}
    for kind, idx, x, y, im in objects:
        identity = (kind, idx)
        if identity not in offsets:
            frames = motion_frames(kind, idx, im, load)
            assert all(f.getbbox() for f in frames)
            assert len({f.tobytes() for f in frames}) >= 3, kind
            offsets[identity] = (len(images), len(frames))
            for frame in frames:
                images.append(
                    frame.resize(
                        (frame.width * 2, frame.height * 2), Image.Resampling.NEAREST
                    )
                )
        offset, count = offsets[identity]
        entries.append(
            dict(
                kind=kind,
                x=x * 2,
                y=y * 2,
                offset=offset,
                count=count,
                depth=4901
                if kind == "crown"
                else 14
                if kind in ("reed", "lily")
                else 16,
            )
        )
    atlas(images, 128, 12).save(out / "ambient.png")
    rooms = {a["arena_id"]: [] for a in manifest["arenas"] if a["indoor"]}
    for y, row in enumerate(manifest["arena_grid"]):
        x = 0
        for key, group in groupby(row):
            n = len(list(group))
            if key in rooms:
                rooms[key].append([x * 32, y * 32, n * 32, 32])
            x += n
    seats = {}
    lights = []
    for spot in manifest["spots"]:
        for slot in spot["slots"]:
            if slot.get("kind") not in (
                "chair",
                "bed",
                "bench",
                "sofa",
                "auditorium_seat",
            ):
                continue
            x, y = slot["x"], slot["y"]
            hx, hy = bed_head(x, y) if slot["kind"] == "bed" else (x, y)
            seats[f"{x},{y}"] = dict(
                location=spot["location_id"],
                kind=slot["kind"],
                head=[hx - x, hy - y],
                facing=slot["facing"],
            )
    if furniture and bed_crop:
        for _, key, members, origin, boxes, im in furniture:
            if not key.startswith("bed_"):
                continue
            slot = members[0]
            coord = f"{slot['x']},{slot['y']}"
            entry = seats[coord]
            raw = bed_crop(key)
            if raw.size != im.size:
                raw = raw.resize(im.size, Image.Resampling.NEAREST)
            if entry["head"][0] > 0:
                raw = raw.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            pillow = [
                (px, py)
                for py in range(raw.height)
                for px in range(raw.width)
                if raw.getpixel((px, py))[3] > 200
                and min(raw.getpixel((px, py))[:3]) > 195
            ]
            assert pillow, f"No pillow pixels found for {key} at {coord}"
            pl, pt, pr, pb = (
                min(px for px, _ in pillow),
                min(py for _, py in pillow),
                max(px for px, _ in pillow) + 1,
                max(py for _, py in pillow) + 1,
            )
            ml, mt, mr, mb = boxes[0]
            sl, st, sr, sb = min(pl, ml), min(pt, mt), max(pr, mr), max(pb, mb)
            ox, oy = origin
            sleep_box = [(ox + sl) * 2, (oy + st) * 2, (ox + sr) * 2, (oy + sb) * 2]
            bed_box = [ox * 2, oy * 2, (ox + im.width) * 2, (oy + im.height) * 2]
            entry["sleep"] = [
                round((sleep_box[0] + sleep_box[2]) / 2, 1),
                round((sleep_box[1] + sleep_box[3]) / 2, 1),
            ]
            entry["sleepBox"] = sleep_box
            entry["bedBox"] = bed_box
    for key, (x, y), im in props:
        if key.startswith("window") or key in ("fireplace_lit", "study_desk_lamp"):
            lights.append(
                [
                    2 * x + im.width,
                    2 * y + im.height,
                    32 if key.startswith("window") else 52,
                ]
            )
    # Centre each foot (including its shadow) on a grass tile beside a path.
    verges = [
        (1, 33),
        (16, 21),
        (27, 28),
        (44, 24),
        (53, 15),
        (73, 28),
        (56, 39),
        (39, 43),
        (20, 42),
    ]
    posts = []
    for x, y in verges:
        assert blueprint["ground"][y][x] in grass_ids
        assert any(
            blueprint["ground"][y + dy][x + dx] in road_ids
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
        )
        assert not (
            manifest["collision_grid"][y][x]
            or blueprint["water_mask"][y][x]
            or blueprint["walls"][y][x]
            or blueprint["furniture"][y][x]
            or f"{x},{y}" in seats
        )
        posts.append([32 * x + 16, 32 * y + 16])
    masks = room_masks(rooms, blueprint, out)
    assert len(seats) == 129 and len(rooms) == 19
    return dict(
        poses=seats,
        sceneObjects=entries,
        lighting=dict(
            rooms=rooms,
            lights=lights,
            trees=blueprint["ginkgo_trees"],
            posts=posts,
            masks=masks,
        ),
    )


def room_masks(rooms, blueprint, out):
    # A tile occupies 8 texels in the light map. Cast onto the actual wall
    # faces above each floor, and through openings only along the door axis.
    walls = blueprint["walls"]
    doors = set(blueprint["doors"])
    width, height = len(walls[0]) * 8, len(walls) * 8
    layers, bounds = [], {}
    cursor = 0
    for room, runs in rooms.items():
        mask = Image.new("L", (width, height))
        draw = ImageDraw.Draw(mask)
        cells = {
            (x // 32, y // 32)
            for left, y, w, _ in runs
            for x in range(left, left + w, 32)
        }
        spill = Image.new("L", mask.size)
        rays = ImageDraw.Draw(spill)
        for x, y in cells:
            left, top = x * 8, y * 8
            # Dim the corners away from the centre of each run of floor.
            neighbors = sum(
                (x + dx, y + dy) in cells
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))
            )
            draw.rectangle((left, top, left + 7, top + 7), 150 + neighbors * 24)
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nx, ny = x + dx, y + dy
                if (nx, ny) in cells:
                    continue
                if (nx, ny) in doors:
                    extent = 2 if (nx + dx, ny + dy) in doors else 1
                    for d in range(8 * extent + 16):
                        cx, cy = left + 4 + dx * (4 + d), top + 4 + dy * (4 + d)
                        half = 4 + max(0, d - 8 * extent) // 3
                        rays.line(
                            (
                                cx - dy * half,
                                cy - dx * half,
                                cx + dy * half,
                                cy + dx * half,
                            ),
                            int(212 * (1 - d / (8 * extent + 16))),
                        )
                elif walls[ny][nx]:
                    # North walls can occupy two full tiles. Side jambs
                    # and the cutaway wall face south occupy half a tile.
                    depth = (15 if walls[ny - 1][nx] else 7) if dy < 0 else 5
                    for d in range(depth):
                        cx, cy = left + 4 + dx * (4 + d), top + 4 + dy * (4 + d)
                        draw.line(
                            (cx - dy * 4, cy - dx * 4, cx + dy * 4, cy + dx * 4),
                            187 - 75 * d // depth,
                        )
        direct = ImageChops.lighter(mask, spill.filter(ImageFilter.GaussianBlur(1.6)))
        soft = Image.blend(
            direct.filter(ImageFilter.GaussianBlur(2.6)),
            direct.filter(ImageFilter.GaussianBlur(8)),
            0.29,
        )
        x0, y0, x1, y1 = soft.getbbox()
        layers.append(soft.crop((x0, y0, x1, y1)))
        bounds[room] = [x0 * 4, y0 * 4, cursor, x1 - x0, y1 - y0]
        cursor += y1 - y0
    atlas = Image.new("RGBA", (max(im.width for im in layers), cursor))
    cursor = 0
    for im in layers:
        layer = Image.new("RGBA", im.size, (255, 205, 127, 255))
        layer.putalpha(im)
        atlas.paste(layer, (0, cursor))
        cursor += im.height
    atlas.save(out / "light-masks.png")
    return bounds
