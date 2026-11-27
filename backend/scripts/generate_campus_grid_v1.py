"""Deterministic single-source generator for the original 60x40 campus-grid-v1 map.

Outputs:
  - backend/app/assets/maps/campus-grid-v1/manifest.json
  - frontend/public/maps/campus-grid-v1/tiled.json

All geometry, tile layers, collision grid, arena grid, and named interaction spots
are 100% project-authored (zero third-party proprietary pixel art).
"""
from __future__ import annotations

from collections import deque
import json
from pathlib import Path

MAP_ID = "campus-grid-v1"
MAP_VERSION = 1
MAP_NAME = "校园格子地图 v1"
TILE_SIZE_PX = 32
WIDTH_TILES = 60
HEIGHT_TILES = 40
MS_PER_TILE = 350
TILED_MAP_URL = f"/maps/{MAP_ID}/tiled.json"

# Tile GIDs for the self-authored Tiled JSON layers (1-based; 0 = empty)
GID_GRASS = 1
GID_PATH = 2
GID_FLOOR_WOOD = 3
GID_FLOOR_STONE = 4
GID_WATER = 5
GID_WALL = 6
GID_FURNITURE = 7
GID_COLLISION_BLOCK = 8

SECTORS = [
    {"sector_id": "teaching-building", "name": "教学楼"},
    {"sector_id": "library", "name": "图书馆"},
    {"sector_id": "activity-center", "name": "学生活动中心"},
    {"sector_id": "dormitory", "name": "学生宿舍区"},
    {"sector_id": "cafeteria", "name": "校园食堂与咖啡角"},
    {"sector_id": "campus-grounds", "name": "校园广场与花园"},
]

ARENAS = [
    {"arena_id": "lecture-hall", "sector_id": "teaching-building", "name": "第一阶梯教室", "indoor": True},
    {"arena_id": "seminar-room", "sector_id": "teaching-building", "name": "教学楼研讨室", "indoor": True},
    {"arena_id": "library-hall", "sector_id": "library", "name": "图书馆阅览大厅", "indoor": True},
    {"arena_id": "library-study-room", "sector_id": "library", "name": "图书馆静谧研习间", "indoor": True},
    {"arena_id": "activity-room", "sector_id": "activity-center", "name": "社团活动室", "indoor": True},
    {"arena_id": "dorm-hall", "sector_id": "dormitory", "name": "宿舍一层大厅", "indoor": True},
    {"arena_id": "dorm-west-wing", "sector_id": "dormitory", "name": "宿舍自习翼楼", "indoor": True},
    {"arena_id": "cafeteria-dining", "sector_id": "cafeteria", "name": "食堂用餐大厅", "indoor": True},
    {"arena_id": "campus-cafe", "sector_id": "cafeteria", "name": "校园咖啡角", "indoor": True},
    {"arena_id": "central-plaza", "sector_id": "campus-grounds", "name": "校园中心广场", "indoor": False},
    {"arena_id": "campus-garden", "sector_id": "campus-grounds", "name": "南侧草坪花园", "indoor": False},
]

# (location_id, name, sector_id, arena_id, object_name, tx, ty, capacity, default_tags)
SPOT_SPECS: list[tuple[str, str, str, str, str, int, int, int | None, list[str]]] = [
    # Teaching Building (5 spots)
    ("lecture-podium", "阶梯教室讲台", "teaching-building", "lecture-hall", "讲台", 7, 5, 2, ["lecture", "teach"]),
    ("lecture-seats-front", "阶梯教室前排课桌", "teaching-building", "lecture-hall", "前排课桌", 7, 9, 6, ["lecture", "study"]),
    ("lecture-seats-back", "阶梯教室后排课桌", "teaching-building", "lecture-hall", "后排课桌", 7, 13, 6, ["lecture", "study"]),
    ("seminar-table", "研讨室圆桌", "teaching-building", "seminar-room", "研讨长桌", 16, 8, 6, ["seminar", "discussion"]),
    ("seminar-whiteboard", "研讨室白板区", "teaching-building", "seminar-room", "白板区", 16, 12, 4, ["seminar", "brainstorm"]),
    # Library (4 spots)
    ("library-desk-1", "图书馆靠窗书桌", "library", "library-hall", "靠窗书桌", 27, 8, 4, ["study", "quiet"]),
    ("library-desk-2", "图书馆中央书桌", "library", "library-hall", "中央书桌", 31, 8, 4, ["study", "quiet"]),
    ("library-stacks", "图书馆期刊书架区", "library", "library-hall", "期刊书架", 29, 13, 4, ["reading", "books"]),
    ("library-carrel", "静谧研习隔间", "library", "library-study-room", "独立隔间", 37, 8, 2, ["study", "focus"]),
    # Activity Center (3 spots)
    ("activity-stage", "活动室展示区", "activity-center", "activity-room", "展示台", 51, 5, 6, ["club", "presentation"]),
    ("activity-table", "活动室社团圆桌", "activity-center", "activity-room", "社团圆桌", 51, 10, 8, ["club", "social"]),
    ("activity-corner", "活动室茶水棋牌角", "activity-center", "activity-room", "茶水角", 48, 12, 4, ["club", "relax"]),
    # Dormitory (5 spots)
    ("dorm-lounge", "宿舍一层沙发区", "dormitory", "dorm-hall", "休息沙发", 6, 27, 6, ["rest", "social"]),
    ("dorm-noticeboard", "宿舍公告栏", "dormitory", "dorm-hall", "宿舍公告栏", 12, 27, 4, ["notice", "info"]),
    ("dorm-room-a", "宿舍西区A桌位", "dormitory", "dorm-west-wing", "A号书桌", 5, 34, 3, ["dorm", "rest"]),
    ("dorm-room-b", "宿舍中区B桌位", "dormitory", "dorm-west-wing", "B号书桌", 10, 34, 3, ["dorm", "rest"]),
    ("dorm-room-c", "宿舍东区C桌位", "dormitory", "dorm-west-wing", "C号书桌", 14, 34, 3, ["dorm", "rest"]),
    # Cafeteria & Cafe (5 spots)
    ("cafeteria-counter", "食堂打饭窗口", "cafeteria", "cafeteria-dining", "打饭窗口", 43, 27, 6, ["food", "queue"]),
    ("cafeteria-table-1", "食堂西区餐桌", "cafeteria", "cafeteria-dining", "西区餐桌", 41, 32, 6, ["food", "social"]),
    ("cafeteria-table-2", "食堂东区餐桌", "cafeteria", "cafeteria-dining", "东区餐桌", 46, 32, 6, ["food", "social"]),
    ("cafe-bar", "咖啡角点单吧台", "cafeteria", "campus-cafe", "咖啡吧台", 53, 28, 4, ["coffee", "social"]),
    ("cafe-window", "咖啡角窗边座", "cafeteria", "campus-cafe", "窗边座", 53, 33, 4, ["coffee", "study"]),
    # Campus Grounds (4 spots)
    ("plaza-fountain", "中心广场喷泉长椅", "campus-grounds", "central-plaza", "喷泉长椅", 28, 20, 6, ["outdoor", "social"]),
    ("plaza-bulletin", "校园主公告牌", "campus-grounds", "central-plaza", "主公告牌", 33, 20, 6, ["outdoor", "notice"]),
    ("garden-bench", "花园林荫木椅", "campus-grounds", "campus-garden", "林荫木椅", 22, 28, 4, ["outdoor", "relax"]),
    ("garden-pavilion", "湖畔凉亭", "campus-grounds", "campus-garden", "湖畔凉亭", 33, 29, 6, ["outdoor", "social"]),
]


def _fill_rect(grid: list[list], x0: int, y0: int, x1: int, y1: int, value) -> None:
    for y in range(y0, y1 + 1):
        for x in range(x0, x1 + 1):
            grid[y][x] = value


def _draw_wall_box(
    collision: list[list[int]], walls: list[list[int]], x0: int, y0: int, x1: int, y1: int
) -> None:
    for x in range(x0, x1 + 1):
        collision[y0][x] = 1
        collision[y1][x] = 1
        walls[y0][x] = GID_WALL
        walls[y1][x] = GID_WALL
    for y in range(y0, y1 + 1):
        collision[y][x0] = 1
        collision[y][x1] = 1
        walls[y][x0] = GID_WALL
        walls[y][x1] = GID_WALL


def _open_door(
    collision: list[list[int]], walls: list[list[int]], ground: list[list[int]],
    arena_grid: list[list[str | None]], coords: list[tuple[int, int]],
    arena_id: str, floor_gid: int = GID_PATH,
) -> None:
    for x, y in coords:
        collision[y][x] = 0
        walls[y][x] = 0
        ground[y][x] = floor_gid
        arena_grid[y][x] = arena_id


def build_campus_grid_v1() -> tuple[dict, dict]:
    collision: list[list[int]] = [[0 for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]
    arena_grid: list[list[str | None]] = [[None for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]
    ground: list[list[int]] = [[GID_GRASS for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]
    walls: list[list[int]] = [[0 for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]
    furniture: list[list[int]] = [[0 for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]

    # 1. Default outdoor arenas
    _fill_rect(arena_grid, 1, 1, 58, 23, "central-plaza")
    _fill_rect(arena_grid, 1, 24, 58, 38, "campus-garden")

    # Main paved walkways across outdoor plaza & garden
    _fill_rect(ground, 1, 17, 58, 23, GID_PATH)
    _fill_rect(ground, 21, 1, 23, 16, GID_PATH)
    _fill_rect(ground, 42, 1, 44, 16, GID_PATH)
    _fill_rect(ground, 18, 24, 20, 37, GID_PATH)
    _fill_rect(ground, 35, 24, 37, 37, GID_PATH)
    _fill_rect(ground, 21, 27, 34, 29, GID_PATH)

    # Outer perimeter walls
    _draw_wall_box(collision, walls, 0, 0, WIDTH_TILES - 1, HEIGHT_TILES - 1)
    for x in range(WIDTH_TILES):
        arena_grid[0][x] = None
        arena_grid[HEIGHT_TILES - 1][x] = None
    for y in range(HEIGHT_TILES):
        arena_grid[y][0] = None
        arena_grid[y][WIDTH_TILES - 1] = None

    # 2. Teaching Building (x: 2..20, y: 2..16)
    _fill_rect(ground, 3, 3, 19, 15, GID_FLOOR_WOOD)
    _fill_rect(arena_grid, 3, 3, 12, 15, "lecture-hall")
    _fill_rect(arena_grid, 14, 3, 19, 15, "seminar-room")
    _draw_wall_box(collision, walls, 2, 2, 20, 16)
    for y in range(3, 16):
        collision[y][13] = 1
        walls[y][13] = GID_WALL
        arena_grid[y][13] = None
    # Exterior walls carry no arena
    for x in range(2, 21):
        arena_grid[2][x] = None
        arena_grid[16][x] = None
    for y in range(2, 17):
        arena_grid[y][2] = None
        arena_grid[y][20] = None
    _open_door(collision, walls, ground, arena_grid, [(7, 16), (8, 16)], "central-plaza")
    _open_door(collision, walls, ground, arena_grid, [(16, 16), (17, 16)], "central-plaza")
    _open_door(collision, walls, ground, arena_grid, [(13, 9), (13, 10)], "lecture-hall", GID_FLOOR_WOOD)

    # 3. Library (x: 24..41, y: 2..16)
    _fill_rect(ground, 25, 3, 40, 15, GID_FLOOR_WOOD)
    _fill_rect(arena_grid, 25, 3, 34, 15, "library-hall")
    _fill_rect(arena_grid, 36, 3, 40, 15, "library-study-room")
    _draw_wall_box(collision, walls, 24, 2, 41, 16)
    for y in range(3, 16):
        collision[y][35] = 1
        walls[y][35] = GID_WALL
        arena_grid[y][35] = None
    for x in range(24, 42):
        arena_grid[2][x] = None
        arena_grid[16][x] = None
    for y in range(2, 17):
        arena_grid[y][24] = None
        arena_grid[y][41] = None
    _open_door(collision, walls, ground, arena_grid, [(29, 16), (30, 16)], "central-plaza")
    _open_door(collision, walls, ground, arena_grid, [(35, 9), (35, 10)], "library-hall", GID_FLOOR_WOOD)

    # 4. Activity Center (x: 45..57, y: 2..16)
    _fill_rect(ground, 46, 3, 56, 15, GID_FLOOR_WOOD)
    _fill_rect(arena_grid, 46, 3, 56, 15, "activity-room")
    _draw_wall_box(collision, walls, 45, 2, 57, 16)
    for x in range(45, 58):
        arena_grid[2][x] = None
        arena_grid[16][x] = None
    for y in range(2, 17):
        arena_grid[y][45] = None
        arena_grid[y][57] = None
    _open_door(collision, walls, ground, arena_grid, [(50, 16), (51, 16)], "central-plaza")

    # 5. Dormitory (x: 2..17, y: 24..37)
    _fill_rect(ground, 3, 25, 16, 36, GID_FLOOR_WOOD)
    _fill_rect(arena_grid, 3, 25, 16, 29, "dorm-hall")
    _fill_rect(arena_grid, 3, 31, 16, 36, "dorm-west-wing")
    _draw_wall_box(collision, walls, 2, 24, 17, 37)
    for x in range(3, 17):
        collision[30][x] = 1
        walls[30][x] = GID_WALL
        arena_grid[30][x] = None
    for x in range(2, 18):
        arena_grid[24][x] = None
        arena_grid[37][x] = None
    for y in range(24, 38):
        arena_grid[y][2] = None
        arena_grid[y][17] = None
    _open_door(collision, walls, ground, arena_grid, [(9, 24), (10, 24)], "central-plaza")
    _open_door(collision, walls, ground, arena_grid, [(9, 30), (10, 30)], "dorm-hall", GID_FLOOR_WOOD)

    # 6. Cafeteria & Cafe (x: 38..57, y: 24..37)
    _fill_rect(ground, 39, 25, 56, 36, GID_FLOOR_STONE)
    _fill_rect(arena_grid, 39, 25, 48, 36, "cafeteria-dining")
    _fill_rect(arena_grid, 50, 25, 56, 36, "campus-cafe")
    _draw_wall_box(collision, walls, 38, 24, 57, 37)
    for y in range(25, 37):
        collision[y][49] = 1
        walls[y][49] = GID_WALL
        arena_grid[y][49] = None
    for x in range(38, 58):
        arena_grid[24][x] = None
        arena_grid[37][x] = None
    for y in range(24, 38):
        arena_grid[y][38] = None
        arena_grid[y][57] = None
    _open_door(collision, walls, ground, arena_grid, [(43, 24), (44, 24)], "central-plaza")
    _open_door(collision, walls, ground, arena_grid, [(52, 24), (53, 24)], "central-plaza")
    _open_door(collision, walls, ground, arena_grid, [(49, 30), (49, 31)], "cafeteria-dining", GID_FLOOR_STONE)

    # 7. Decorative solid obstacles (fountain, garden pond, bookshelves, counters)
    for x, y in [(29, 20), (30, 20)]:  # Plaza fountain center
        collision[y][x] = 1
        ground[y][x] = GID_WATER
    for y in range(32, 35):  # Garden ornamental pond
        for x in range(25, 31):
            collision[y][x] = 1
            ground[y][x] = GID_WATER
    # Library shelves & desk props (never blocking spots or doors)
    for x, y in [
        (26, 4), (27, 4), (28, 4), (31, 4), (32, 4), (33, 4),
        (26, 11), (27, 11), (31, 11), (32, 11),
        (4, 7), (5, 7), (9, 7), (10, 7),
        (4, 11), (5, 11), (9, 11), (10, 11),
        (40, 26), (41, 26), (45, 26), (46, 26),
        (51, 27), (52, 27), (54, 27), (55, 27),
    ]:
        collision[y][x] = 1
        furniture[y][x] = GID_FURNITURE

    spots = []
    for location_id, name, sector_id, arena_id, object_name, tx, ty, capacity, tags in SPOT_SPECS:
        assert collision[ty][tx] == 0, f"Spot {location_id} at ({tx},{ty}) is blocked!"
        assert arena_grid[ty][tx] == arena_id, (
            f"Spot {location_id} arena mismatch: expected {arena_id}, got {arena_grid[ty][tx]}"
        )
        spots.append({
            "location_id": location_id,
            "name": name,
            "sector_id": sector_id,
            "arena_id": arena_id,
            "object_name": object_name,
            "tile": {"x": tx, "y": ty},
            "position": {
                "x": (tx + 0.5) * TILE_SIZE_PX,
                "y": (ty + 0.5) * TILE_SIZE_PX,
            },
            "capacity": capacity,
            "default_tags": tags,
        })

    # Verify full 4-neighbor pairwise connectivity across all spots
    origin = (spots[0]["tile"]["x"], spots[0]["tile"]["y"])
    visited = {origin}
    queue = deque([origin])
    while queue:
        cx, cy = queue.popleft()
        for dx, dy in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            nx, ny = cx + dx, cy + dy
            if 0 <= nx < WIDTH_TILES and 0 <= ny < HEIGHT_TILES and collision[ny][nx] == 0 and (nx, ny) not in visited:
                visited.add((nx, ny))
                queue.append((nx, ny))
    for spot in spots:
        coord = (spot["tile"]["x"], spot["tile"]["y"])
        assert coord in visited, f"Spot {spot['location_id']} at {coord} is unreachable!"

    manifest = {
        "map_id": MAP_ID,
        "version": MAP_VERSION,
        "name": MAP_NAME,
        "tile_size_px": TILE_SIZE_PX,
        "width_tiles": WIDTH_TILES,
        "height_tiles": HEIGHT_TILES,
        "ms_per_tile": MS_PER_TILE,
        "tiled_map_url": TILED_MAP_URL,
        "sectors": SECTORS,
        "arenas": ARENAS,
        "spots": spots,
        "collision_grid": collision,
        "arena_grid": arena_grid,
    }

    def _flatten(matrix: list[list[int]]) -> list[int]:
        return [cell for row in matrix for cell in row]

    collision_layer_data = [
        GID_COLLISION_BLOCK if cell else 0 for row in collision for cell in row
    ]

    tiled_map = {
        "compressionlevel": -1,
        "height": HEIGHT_TILES,
        "infinite": False,
        "layers": [
            {
                "id": 1,
                "name": "ground",
                "type": "tilelayer",
                "visible": True,
                "opacity": 1,
                "x": 0,
                "y": 0,
                "width": WIDTH_TILES,
                "height": HEIGHT_TILES,
                "data": _flatten(ground),
            },
            {
                "id": 2,
                "name": "walls",
                "type": "tilelayer",
                "visible": True,
                "opacity": 1,
                "x": 0,
                "y": 0,
                "width": WIDTH_TILES,
                "height": HEIGHT_TILES,
                "data": _flatten(walls),
            },
            {
                "id": 3,
                "name": "furniture",
                "type": "tilelayer",
                "visible": True,
                "opacity": 1,
                "x": 0,
                "y": 0,
                "width": WIDTH_TILES,
                "height": HEIGHT_TILES,
                "data": _flatten(furniture),
            },
            {
                "id": 4,
                "name": "collision",
                "type": "tilelayer",
                "visible": False,
                "opacity": 0.4,
                "x": 0,
                "y": 0,
                "width": WIDTH_TILES,
                "height": HEIGHT_TILES,
                "data": collision_layer_data,
            },
            {
                "id": 5,
                "name": "spots",
                "type": "objectgroup",
                "draworder": "topdown",
                "visible": True,
                "opacity": 1,
                "x": 0,
                "y": 0,
                "objects": [
                    {
                        "id": idx + 1,
                        "name": spot["location_id"],
                        "type": spot["arena_id"],
                        "point": True,
                        "x": spot["position"]["x"],
                        "y": spot["position"]["y"],
                        "width": 0,
                        "height": 0,
                        "rotation": 0,
                        "visible": True,
                        "properties": [
                            {"name": "display_name", "type": "string", "value": spot["name"]},
                            {"name": "sector_id", "type": "string", "value": spot["sector_id"]},
                            {"name": "arena_id", "type": "string", "value": spot["arena_id"]},
                            {"name": "object_name", "type": "string", "value": spot["object_name"]},
                            {"name": "tile_x", "type": "int", "value": spot["tile"]["x"]},
                            {"name": "tile_y", "type": "int", "value": spot["tile"]["y"]},
                        ],
                    }
                    for idx, spot in enumerate(spots)
                ],
            },
        ],
        "nextlayerid": 6,
        "nextobjectid": len(spots) + 1,
        "orientation": "orthogonal",
        "renderorder": "right-down",
        "tiledversion": "1.10.2",
        "tileheight": TILE_SIZE_PX,
        "tilesets": [
            {
                "firstgid": 1,
                "name": "campus-procedural-v1",
                "tilewidth": TILE_SIZE_PX,
                "tileheight": TILE_SIZE_PX,
                "tilecount": 8,
                "columns": 8,
                "margin": 0,
                "spacing": 0,
                "tiles": [
                    {"id": 0, "type": "grass"},
                    {"id": 1, "type": "path"},
                    {"id": 2, "type": "floor_wood"},
                    {"id": 3, "type": "floor_stone"},
                    {"id": 4, "type": "water"},
                    {"id": 5, "type": "wall"},
                    {"id": 6, "type": "furniture"},
                    {"id": 7, "type": "collision"},
                ],
            }
        ],
        "tilewidth": TILE_SIZE_PX,
        "type": "map",
        "version": "1.10",
        "width": WIDTH_TILES,
        "properties": [
            {"name": "map_id", "type": "string", "value": MAP_ID},
            {"name": "manifest_version", "type": "int", "value": MAP_VERSION},
            {"name": "license", "type": "string", "value": "Project-original CC0/MIT procedural layout"},
        ],
    }

    return manifest, tiled_map


def main() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    manifest_path = repo_root / "backend" / "app" / "assets" / "maps" / MAP_ID / "manifest.json"
    tiled_path = repo_root / "frontend" / "public" / "maps" / MAP_ID / "tiled.json"
    manifest, tiled_map = build_campus_grid_v1()
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tiled_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tiled_path.write_text(json.dumps(tiled_map, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {manifest_path} ({len(manifest['spots'])} spots, {len(manifest['arenas'])} arenas)")
    print(f"Wrote {tiled_path}")


if __name__ == "__main__":
    main()
