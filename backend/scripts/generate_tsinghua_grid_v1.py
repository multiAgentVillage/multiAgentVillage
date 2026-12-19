"""Deterministic single-source generator for the 84x56 tsinghua-grid-v1 map (v3).

Outputs (100% project-original open-source core):
  - backend/app/assets/maps/tsinghua-grid-v1/manifest.json
  - frontend/public/maps/tsinghua-grid-v1/tiled.json
  - frontend/public/maps/tsinghua-grid-v1/tileset.png
  - Optional: colored arena_id topology verification PNG (--topology-out)

v3 upgrades:
  - Grand Auditorium shifted down 1 tile (dome y=1..8, hall y=8..18) with stepped Beaux-Arts
    wings so dome base meets interior north wall cleanly with zero overlap or bottom clipping.
  - Stepped non-boxy silhouettes (破形) across ALL 6 campus buildings (Old Library stepped carrel,
    Auditorium wings, Zijing Dorm protruding lobby porch, Canteen stepped coffee annex,
    Xuetang stepped seminar wing, Zhaolan Courtyard projecting gatehouse vestibule).
  - Chamfered Great Lawn corners & rounded central plaza hub breaking rigid grid rectangles.
  - Strict programmatic tree-clearance validator guaranteeing ZERO trees touch roads or walls.
"""
from __future__ import annotations

import argparse
from collections import deque
import json
import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

MAP_ID = "tsinghua-grid-v1"
MAP_VERSION = 1
MAP_NAME = "浓缩清华园地图 v1"
TILE_SIZE_PX = 32
WIDTH_TILES = 84
HEIGHT_TILES = 56
MS_PER_TILE = 280
TILED_MAP_URL = f"/maps/{MAP_ID}/tiled.json"
CENTER_AXIS_X = 42.0  # Exact vertical centerline shared by Second Gate, Great Lawn, and Auditorium

# Open-source procedural tileset GIDs (1-based; 0 = empty)
GID_GRASS_SPRING = 1
GID_GRASS_FALL = 2
GID_PATH_COBBLE = 3
GID_PATH_AXIS = 4
GID_WATER_POND = 5
GID_WATER_LILY = 6
GID_BRIDGE_STONE = 7
GID_BRIDGE_WOOD = 8
GID_FLOOR_OAK = 9
GID_FLOOR_WALNUT = 10
GID_FLOOR_PARQUET = 11
GID_FLOOR_CERAMIC = 12
GID_FLOOR_CHECKER = 13
GID_FLOOR_STONE = 14
GID_WALL_REDBRICK = 15
GID_WALL_CREAM = 16
GID_WALL_WOOD = 17
GID_WALL_HEDGE = 18
GID_PROP_DESK = 19
GID_PROP_BED = 20
GID_PROP_FOOD_TABLE = 21
GID_PROP_SOFA = 22
GID_PROP_TREE_GREEN = 23
GID_PROP_TREE_GINKGO = 24
GID_PROP_CHALKBOARD = 25
GID_PROP_SINK = 26
GID_COLLISION_BLOCK = 27
GID_PROP_CHAIR = 28
GID_PROP_AUDITORIUM_SEAT = 29
GID_PROP_BENCH = 30
TILESET_TILE_COUNT = 30
TILESET_COLUMNS = 10

# Mixed locations list the furniture uses first, in the same order as SPOT_SPECS.
# All remaining slots in that location are standing room.
CHAIR = ("chair", "down")
SOFA = ("sofa", "down")
MIXED_USES = {
    "old-lib-reading-corner": [("sofa", "right")] * 2,
    "auditorium-hearth": [SOFA, SOFA],
    "dorm-lobby-lounge": [SOFA, SOFA],
    "dorm-grad-201-study": [("chair", "right")],
    "dorm-grad-202-desk": [CHAIR],
    "dorm-grad-203-study": [CHAIR],
    "dorm-counselor-101-office": [CHAIR, SOFA, SOFA],
    "canteen-coffee-lounge": [SOFA, SOFA, ("sofa", "left")],
    "zhaolan-hall-tea": [CHAIR],
    "zhaolan-prof-1-study": [("chair", "up"), CHAIR],
    "zhaolan-prof-2-study": [("chair", "up"), CHAIR],
}
FREE_SPOTS = {
    "lotus-pavilion", "lotus-stone-bridge", "lotus-wood-walkways", "lotus-waterfall-view",
    "great-lawn-center", "second-gate-arch", "ginkgo-promenade",
}
USE_GIDS = {
    "bed": GID_PROP_BED, "chair": GID_PROP_CHAIR, "auditorium_seat": GID_PROP_AUDITORIUM_SEAT,
    "sofa": GID_PROP_SOFA, "bench": GID_PROP_BENCH,
}
# Target points in tile-index space. A tie faces the table vertically.
TABLE_CENTERS = {
    "old-lib-desks": [(8, 6), (14, 6), (9, 12), (15, 12), (15, 15)],
    "old-lib-carrel-desks": [(22.5, 7), (22.5, 11), (22.5, 14)],
    "xuetang-desks": [(x, y) for y in (46, 49) for x in (59.5, 63.5, 67.5)],
    "dorm-301-desk": [(59.5, 5)],
    "dorm-302-desk": [(68.5, 4)],
    "dorm-303-desk": [(74.5, 7)],
    "canteen-dining-tables": [(61, 35.5), (68, 35.5)],
    "xuetang-seminar-table": [(76, 47.5)],
    "plaza-benches": [(34.5, 31), (49.5, 31)],
}


def table_tiles(location_id: str) -> list[tuple[int, int]]:
    """Three-cell tables centre on a column, two-cell desks between columns."""
    tiles = []
    for x, y in TABLE_CENTERS[location_id]:
        for row in range(math.floor(y), math.ceil(y) + 1):
            tiles.extend((col, row) for col in range(math.ceil(x-1), math.floor(x+1) + 1))
    return tiles


def bed_head(x: int, y: int) -> tuple[int, int]:
    return {(66, 7): (65, 7), (71, 7): (72, 7)}.get((x, y), (x, y-1))


def slot_use(location_id: str, index: int, x: int, y: int) -> tuple[str, str | None]:
    if location_id.endswith(("-bed", "-beds")):
        return "bed", "down"
    if location_id == "auditorium-seats":
        return "auditorium_seat", "up"
    if location_id == "lotus-shore-bench":
        return "bench", "down" if y == 29 else "up"
    if location_id in TABLE_CENTERS:
        cx, cy = min(TABLE_CENTERS[location_id], key=lambda t: math.hypot(t[0] - x, t[1] - y))
        if abs(cx - x) > abs(cy - y):
            direction = "right" if cx > x else "left"
        else:
            direction = "down" if cy > y else "up"
        return ("bench" if location_id == "plaza-benches" else "chair"), direction
    uses = MIXED_USES.get(location_id, [])
    if index < len(uses):
        return uses[index]
    return ("free" if location_id in FREE_SPOTS else "standing"), None


SECTORS = [
    {"sector_id": "old-library", "name": "老馆图书馆"},
    {"sector_id": "auditorium", "name": "清华大礼堂"},
    {"sector_id": "zijing-dorm", "name": "紫荆学生宿舍"},
    {"sector_id": "lotus-pond", "name": "荷塘月色"},
    {"sector_id": "tsinghua-grounds", "name": "二校门与大草坪"},
    {"sector_id": "zijing-canteen", "name": "紫荆园食堂"},
    {"sector_id": "tsinghua-xuetang", "name": "清华学堂"},
    {"sector_id": "zhaolan-courtyard", "name": "照澜园"},
]

ARENAS = [
    {"arena_id": "old-library-hall", "sector_id": "old-library", "name": "老馆阅览大厅", "indoor": True},
    {"arena_id": "old-library-carrel", "sector_id": "old-library", "name": "老馆静谧研习间", "indoor": True},
    {"arena_id": "auditorium-hall", "sector_id": "auditorium", "name": "大礼堂演讲大厅", "indoor": True},
    {"arena_id": "zijing-dorm-hall", "sector_id": "zijing-dorm", "name": "紫荆宿舍起居大厅", "indoor": True},
    {"arena_id": "zijing-washroom", "sector_id": "zijing-dorm", "name": "紫荆公共洗漱间", "indoor": True},
    {"arena_id": "dorm-counselor-101", "sector_id": "zijing-dorm", "name": "辅导员 101 单间", "indoor": True},
    {"arena_id": "dorm-grad-201", "sector_id": "zijing-dorm", "name": "研博 201 单间", "indoor": True},
    {"arena_id": "dorm-grad-202", "sector_id": "zijing-dorm", "name": "研博 202 单间", "indoor": True},
    {"arena_id": "dorm-grad-203", "sector_id": "zijing-dorm", "name": "研博 203 单间", "indoor": True},
    {"arena_id": "dorm-undergrad-301", "sector_id": "zijing-dorm", "name": "本科生 301 宿舍", "indoor": True},
    {"arena_id": "dorm-undergrad-302", "sector_id": "zijing-dorm", "name": "本科生 302 宿舍", "indoor": True},
    {"arena_id": "dorm-undergrad-303", "sector_id": "zijing-dorm", "name": "本科生 303 宿舍", "indoor": True},
    {"arena_id": "shuimu-lotus-pond", "sector_id": "lotus-pond", "name": "荷塘月色与水木清华", "indoor": False},
    {"arena_id": "great-lawn-plaza", "sector_id": "tsinghua-grounds", "name": "大草坪与告示广场", "indoor": False},
    {"arena_id": "second-gate-ginkgo", "sector_id": "tsinghua-grounds", "name": "二校门与银杏大道", "indoor": False},
    {"arena_id": "zijing-dining-hall", "sector_id": "zijing-canteen", "name": "紫荆园食堂大厅", "indoor": True},
    {"arena_id": "zijing-coffee-corner", "sector_id": "zijing-canteen", "name": "留声机咖啡休息角", "indoor": True},
    {"arena_id": "xuetang-classroom", "sector_id": "tsinghua-xuetang", "name": "清华学堂教室", "indoor": True},
    {"arena_id": "xuetang-seminar", "sector_id": "tsinghua-xuetang", "name": "清华学堂研讨室", "indoor": True},
    {"arena_id": "zhaolan-hall", "sector_id": "zhaolan-courtyard", "name": "照澜园门厅茶座", "indoor": True},
    {"arena_id": "zhaolan-prof-1", "sector_id": "zhaolan-courtyard", "name": "照澜园西苑教授单间", "indoor": True},
    {"arena_id": "zhaolan-prof-2", "sector_id": "zhaolan-courtyard", "name": "照澜园东苑教授单间", "indoor": True},
]

# 54 semantic interactive spots + 259 pairwise-disjoint ON-seat / ON-bed / facility walkable slots
# + 13 static read-only info_text descriptions (location_id-level only, never per-slot).
SPOT_SPECS: list[tuple[str, str, str, str, str, list[tuple[int, int]], list[str], str | None]] = [
    # 1. Old Library (5 semantic spots / 41 slots)
    (
        "old-lib-stacks", "老馆藏书架", "old-library", "old-library-hall", "藏书架区",
        [(4, 5), (3, 5), (9, 5), (15, 5), (18, 5), (19, 5), (7, 11), (16, 11)],
        ["reading", "books"],
        "老馆藏书架陈列建筑史、人工智能、人文社科与清华校史文献，二层夹层安静宜查资料。",
    ),
    (
        "old-lib-desks", "老馆阅览桌", "old-library", "old-library-hall", "阅览长桌椅",
        [
            (7, 7), (8, 7), (7, 5), (8, 5), (13, 7), (14, 7), (13, 5), (14, 5),
            (8, 13), (9, 13), (8, 11), (9, 11), (14, 13), (15, 13), (14, 11), (15, 11),
            (14, 16), (15, 16), (14, 14), (15, 14),
        ],
        ["study", "quiet"],
        None,
    ),
    (
        "old-lib-reading-corner", "老馆阅读沙发角", "old-library", "old-library-hall", "摆钟绿沙发",
        [(4, 15), (4, 14), (5, 15), (6, 15)],
        ["reading", "relax"],
        None,
    ),
    (
        "old-lib-carrel-desks", "研习间自习桌", "old-library", "old-library-carrel", "研习自习桌",
        [(23, 8), (23, 12), (23, 15), (22, 8), (22, 12), (22, 15)],
        ["study", "focus"],
        None,
    ),
    (
        "old-lib-carrel-shelves", "研习间书架", "old-library", "old-library-carrel", "专题书架",
        [(24, 9), (24, 10), (21, 7)],
        ["reading", "books"],
        "研习间专题书架收有社团读书会参考书单、哲学史与最新科技评论期刊。",
    ),
    # 2. Grand Auditorium (3 semantic spots / 20 slots)
    (
        "auditorium-stage", "大礼堂演讲台", "auditorium", "auditorium-hall", "演讲台",
        [(41, 11), (42, 11), (40, 11), (43, 11)],
        ["lecture", "speech"],
        "大礼堂讲台备有立式话筒与讲稿夹，今日预告将举行跨学科主题学术讲座。",
    ),
    (
        "auditorium-seats", "大礼堂观众席", "auditorium", "auditorium-hall", "礼堂座席",
        [
            (37, 14), (38, 14), (44, 14), (45, 14),
            (37, 16), (38, 16), (44, 16), (45, 16),
            (39, 14), (46, 14), (39, 16), (46, 16),
        ],
        ["lecture", "social"],
        None,
    ),
    (
        "auditorium-hearth", "大礼堂壁炉沙发", "auditorium", "auditorium-hall", "壁炉沙发座",
        [(32, 15), (33, 15), (32, 13), (33, 13)],
        ["relax", "social"],
        None,
    ),
    # 3. Zijing Student Dormitory (18 semantic spots / 61 slots)
    (
        "dorm-bulletin", "紫荆宿舍公告栏", "zijing-dorm", "zijing-dorm-hall", "宿舍公告栏",
        [(68, 20), (69, 20), (67, 20)],
        ["notice", "info"],
        "宿舍公告栏贴有本周校园活动日程、作息提示与社团招新海报。",
    ),
    (
        "dorm-lobby-lounge", "紫荆宿舍起居厅", "zijing-dorm", "zijing-dorm-hall", "起居大厅沙发",
        [(70, 21), (71, 21), (69, 22), (70, 22), (68, 22), (65, 23)],
        ["rest", "social"],
        None,
    ),
    (
        "dorm-washroom-sinks", "紫荆洗漱洗手台", "zijing-dorm", "zijing-washroom", "镜面洗手台",
        [(74, 15), (75, 15), (79, 15), (80, 15)],
        ["wash", "routine"],
        None,
    ),
    (
        "dorm-washroom-shower", "紫荆洗漱淋浴区", "zijing-dorm", "zijing-washroom", "淋浴与浴区",
        [(76, 16), (76, 17), (79, 16), (79, 17)],
        ["wash", "routine"],
        None,
    ),
    (
        "dorm-301-beds", "301宿舍床位", "zijing-dorm", "dorm-undergrad-301", "301四张床",
        [(56, 4), (56, 7), (63, 4), (63, 7)],
        ["sleep", "bed", "dorm"],
        None,
    ),
    (
        "dorm-301-desk", "301宿舍书桌", "zijing-dorm", "dorm-undergrad-301", "301学习书桌",
        [(59, 4), (60, 4), (59, 6), (60, 6)],
        ["dorm", "study"],
        None,
    ),
    (
        "dorm-302-beds", "302宿舍床位", "zijing-dorm", "dorm-undergrad-302", "302四张床",
        [(65, 4), (72, 4), (66, 7), (71, 7)],
        ["sleep", "bed", "dorm"],
        None,
    ),
    (
        "dorm-302-desk", "302宿舍书桌", "zijing-dorm", "dorm-undergrad-302", "302合用书桌",
        [(68, 3), (69, 5), (68, 5), (69, 3)],
        ["dorm", "study"],
        None,
    ),
    (
        "dorm-303-beds", "303宿舍床位", "zijing-dorm", "dorm-undergrad-303", "303四张床(含预留空床)",
        [(74, 4), (76, 4), (80, 4), (80, 7)],
        ["sleep", "bed", "dorm", "player_reserve"],
        None,
    ),
    (
        "dorm-303-desk", "303宿舍书桌", "zijing-dorm", "dorm-undergrad-303", "303拐角书桌",
        [(74, 6), (75, 6), (76, 7)],
        ["dorm", "study"],
        None,
    ),
    (
        "dorm-grad-201-bed", "研博201床位", "zijing-dorm", "dorm-grad-201", "201单人床",
        [(56, 15)],
        ["sleep", "bed", "dorm"],
        None,
    ),
    (
        "dorm-grad-201-study", "研博201书桌书架", "zijing-dorm", "dorm-grad-201", "201书桌与书架",
        [(59, 16), (60, 15), (61, 15), (60, 14)],
        ["dorm", "study", "books"],
        None,
    ),
    (
        "dorm-grad-202-bed", "研博202床位", "zijing-dorm", "dorm-grad-202", "202单人床",
        [(72, 15)],
        ["sleep", "bed", "dorm"],
        None,
    ),
    (
        "dorm-grad-202-desk", "研博202书桌", "zijing-dorm", "dorm-grad-202", "202电脑书桌",
        [(69, 15), (68, 15), (70, 16)],
        ["dorm", "study"],
        None,
    ),
    (
        "dorm-grad-203-bed", "研博203床位", "zijing-dorm", "dorm-grad-203", "203单人床",
        [(80, 21)],
        ["sleep", "bed", "dorm"],
        None,
    ),
    (
        "dorm-grad-203-study", "研博203书桌书架", "zijing-dorm", "dorm-grad-203", "203创作书桌书架",
        [(76, 22), (75, 22), (75, 20), (74, 21)],
        ["dorm", "study", "books"],
        None,
    ),
    (
        "dorm-counselor-101-bed", "辅导员101床位", "zijing-dorm", "dorm-counselor-101", "101单人床",
        [(56, 21)],
        ["sleep", "bed", "counselor"],
        None,
    ),
    (
        "dorm-counselor-101-office", "辅导员101办公谈心角", "zijing-dorm", "dorm-counselor-101", "101办公桌与谈心沙发",
        [(59, 23), (60, 21), (61, 21), (58, 23), (59, 20), (58, 20)],
        ["dorm", "counselor", "social"],
        None,
    ),
    # 4. Lotus Pond / Shuimu Tsinghua (5 semantic spots / 26 slots)
    (
        "lotus-pavilion", "荷塘八角亭", "lotus-pond", "shuimu-lotus-pond", "荷塘八角亭",
        [(14, 30), (13, 30), (15, 30), (13, 29), (15, 29), (14, 31)],
        ["outdoor", "scenic"],
        "荷塘八角亭四面环水、荷叶田田，正对石桥与小瀑布，是写生、摄影与静思胜地。",
    ),
    (
        "lotus-stone-bridge", "荷塘石桥", "lotus-pond", "shuimu-lotus-pond", "荷塘石桥",
        [(21, 29), (21, 30), (19, 29), (23, 29), (19, 30), (23, 30)],
        ["outdoor", "photo"],
        None,
    ),
    (
        "lotus-wood-walkways", "水木木栈桥", "lotus-pond", "shuimu-lotus-pond", "南北木栈桥",
        [(13, 35), (14, 35), (13, 33), (14, 37), (13, 23), (14, 24)],
        ["outdoor", "walk"],
        None,
    ),
    (
        "lotus-waterfall-view", "荷塘瀑布观景台", "lotus-pond", "shuimu-lotus-pond", "瀑布观景石台",
        [(4, 23), (5, 23), (4, 24), (5, 24)],
        ["outdoor", "scenic"],
        None,
    ),
    (
        "lotus-shore-bench", "荷塘湖畔长椅", "lotus-pond", "shuimu-lotus-pond", "湖畔长椅",
        [(5, 29), (4, 31), (5, 31), (4, 29)],
        ["outdoor", "relax"],
        None,
    ),
    # 5. Tsinghua Grounds (5 semantic spots / 30 slots)
    (
        "great-lawn-center", "大草坪中央广场", "tsinghua-grounds", "great-lawn-plaza", "大草坪中轴广场",
        [(41, 30), (42, 30), (41, 29), (42, 29), (40, 30), (43, 30)],
        ["outdoor", "hub"],
        None,
    ),
    (
        "plaza-notice-board", "大草坪公告牌", "tsinghua-grounds", "great-lawn-plaza", "校园主公告牌",
        [(47, 25), (48, 25), (47, 26), (48, 26)],
        ["outdoor", "notice"],
        "大草坪主公告牌张贴今日校园活动总览：老馆读书会、大礼堂学术讲座、荷塘摄影采风与学堂研讨沙龙。",
    ),
    (
        "plaza-benches", "大草坪石栏长椅", "tsinghua-grounds", "great-lawn-plaza", "东西石栏桌椅",
        [(34, 30), (35, 30), (49, 30), (50, 30), (34, 32), (35, 32), (49, 32), (50, 32)],
        ["outdoor", "social"],
        None,
    ),
    (
        "second-gate-arch", "二校门牌坊", "tsinghua-grounds", "second-gate-ginkgo", "二校门牌坊",
        [(41, 49), (42, 49), (41, 51), (42, 51), (41, 47), (42, 47)],
        ["landmark", "outdoor"],
        "清华标志性汉白玉牌坊“清华园”，南接秋色银杏大道，北直通大草坪与大礼堂中轴线。",
    ),
    (
        "ginkgo-promenade", "银杏林荫大道", "tsinghua-grounds", "second-gate-ginkgo", "银杏大道",
        [(27, 47), (31, 47), (34, 47), (51, 47), (49, 47), (24, 47)],
        ["outdoor", "scenic"],
        None,
    ),
    # 6. Zijing Canteen & Stepped Coffee Corner (5 semantic spots / 33 slots)
    (
        "canteen-counter", "紫荆食堂打餐台", "zijing-canteen", "zijing-dining-hall", "连续打餐长台",
        [(64, 33), (60, 33), (62, 33), (66, 33), (68, 33), (59, 33)],
        ["food", "queue"],
        "紫荆食堂打餐台供应热汤、时蔬沙拉、烘焙面包、香烤派与今日特供简餐，可按需取餐。",
    ),
    (
        "canteen-kitchen", "紫荆食堂后厨", "zijing-canteen", "zijing-dining-hall", "后厨灶台与备餐区",
        [(64, 31), (59, 31), (61, 31), (66, 31), (69, 31)],
        ["food", "kitchen"],
        None,
    ),
    (
        "canteen-dining-tables", "紫荆食堂餐桌区", "zijing-canteen", "zijing-dining-hall", "美食圆桌与长桌椅",
        [
            (59, 36), (63, 36), (61, 37), (67, 37), (69, 37), (66, 36),
            (60, 34), (62, 34), (60, 37), (67, 34), (69, 34), (70, 36),
        ],
        ["food", "social"],
        None,
    ),
    (
        "canteen-coffee-bar", "紫荆咖啡吧台", "zijing-canteen", "zijing-coffee-corner", "手冲咖啡吧台",
        [(75, 33), (77, 33), (76, 33), (78, 33)],
        ["coffee", "social"],
        "咖啡吧台供应手冲单品咖啡、拿铁与轻食甜点，留声机旁适合轻声交流与约稿。",
    ),
    (
        "canteen-coffee-lounge", "咖啡角沙发座", "zijing-canteen", "zijing-coffee-corner", "绿沙发留声机休息角",
        [(74, 36), (75, 36), (79, 35), (76, 36), (77, 35), (78, 37)],
        ["coffee", "relax"],
        None,
    ),
    # 7. Tsinghua Xuetang (6 semantic spots / 29 slots)
    (
        "xuetang-podium", "清华学堂讲台", "tsinghua-xuetang", "xuetang-classroom", "黑板讲台",
        [(64, 45), (63, 45), (65, 45)],
        ["lecture", "teach"],
        None,
    ),
    (
        "xuetang-notice", "学堂课程公告栏", "tsinghua-xuetang", "xuetang-classroom", "课程公告栏",
        [(59, 44), (60, 44)],
        ["notice", "study"],
        "学堂课程公告栏公布本周公开课与算法、建筑跨学科研讨时间表。",
    ),
    (
        "xuetang-bookshelf", "学堂教室书架", "tsinghua-xuetang", "xuetang-classroom", "参考书架",
        [(58, 45), (58, 44)],
        ["books", "study"],
        "教室参考书架放有微积分、算法导论与建筑制图等公共讲义。",
    ),
    (
        "xuetang-desks", "清华学堂课桌区", "tsinghua-xuetang", "xuetang-classroom", "课桌椅区",
        [
            (59, 47), (60, 47), (63, 47), (64, 47), (67, 47), (68, 47),
            (59, 50), (60, 50), (63, 50), (64, 50), (67, 50), (68, 50),
        ],
        ["lecture", "study"],
        None,
    ),
    (
        "xuetang-seminar-table", "学堂研讨圆桌", "tsinghua-xuetang", "xuetang-seminar", "学术研讨圆桌",
        [(75, 46), (77, 46), (74, 48), (78, 48), (75, 49), (77, 49)],
        ["seminar", "discussion"],
        None,
    ),
    (
        "xuetang-seminar-shelves", "学堂研讨文献架", "tsinghua-xuetang", "xuetang-seminar", "研讨室文献架",
        [(78, 46), (79, 46), (73, 46), (74, 45)],
        ["books", "seminar"],
        "研讨室文献架整齐收录近期论文预印本与建筑/系统设计图册。",
    ),
    # 8. Zhaolan Courtyard (7 semantic spots / 19 slots)
    (
        "zhaolan-hall-tea", "照澜园门厅茶座", "zhaolan-courtyard", "zhaolan-hall", "照澜园茶座",
        [(11, 50), (10, 51), (12, 51)],
        ["faculty", "social"],
        "照澜园教师独栋门厅，备有清茶小桌，供两位教授日常品茗会客与探讨学术。",
    ),
    (
        "zhaolan-prof-1-bed", "西苑教授床位", "zhaolan-courtyard", "zhaolan-prof-1", "西苑教授床铺",
        [(3, 51)],
        ["sleep", "bed", "faculty"],
        None,
    ),
    (
        "zhaolan-prof-1-study", "西苑教授书案书架", "zhaolan-courtyard", "zhaolan-prof-1", "西苑教授书案与藏书",
        [(6, 47), (6, 50), (8, 46), (7, 47), (7, 50)],
        ["faculty", "study", "books"],
        None,
    ),
    (
        "zhaolan-prof-1-wash", "西苑教授洗漱台", "zhaolan-courtyard", "zhaolan-prof-1", "西苑私卫洗手台",
        [(4, 45), (4, 46)],
        ["wash", "faculty"],
        None,
    ),
    (
        "zhaolan-prof-2-bed", "东苑教授床位", "zhaolan-courtyard", "zhaolan-prof-2", "东苑教授床铺",
        [(19, 51)],
        ["sleep", "bed", "faculty"],
        None,
    ),
    (
        "zhaolan-prof-2-study", "东苑教授书案书架", "zhaolan-courtyard", "zhaolan-prof-2", "东苑教授书案与藏书",
        [(16, 47), (15, 50), (14, 46), (15, 47), (16, 50)],
        ["faculty", "study", "books"],
        None,
    ),
    (
        "zhaolan-prof-2-wash", "东苑教授洗漱台", "zhaolan-courtyard", "zhaolan-prof-2", "东苑私卫洗手台",
        [(18, 45), (18, 46)],
        ["wash", "faculty"],
        None,
    ),
]

# Shared landmark anchor coordinates (32px/tile)
# Auditorium dome shifted DOWN 1 tile to tile_y=1 (y=1..8) -> sits cleanly atop hall north wall y=8..9!
LANDMARK_SPECS = [
    {
        "id": "second-gate",
        "tile_x": 37,
        "tile_y": 45,
        "width_tiles": 10,
        "height_tiles": 6,
        "base_url": "/maps/tsinghua-grid-v1/landmarks/second-gate-base.png",
        "foreground_url": "/maps/tsinghua-grid-v1/landmarks/second-gate-lintel.png",
        "foreground_depth_y": 50.2 * TILE_SIZE_PX,
    },
    {
        "id": "auditorium-dome",
        "tile_x": 35,
        "tile_y": 0,
        "width_tiles": 14,
        "height_tiles": 8,
        "base_url": "/maps/tsinghua-grid-v1/landmarks/auditorium-dome.png",
        "foreground_url": None,
        "foreground_depth_y": None,
    },
    {
        "id": "lotus-pavilion",
        "tile_x": 11,
        "tile_y": 25,
        "width_tiles": 7,
        "height_tiles": 6,
        "base_url": "/maps/tsinghua-grid-v1/landmarks/lotus-pavilion-base.png",
        "foreground_url": "/maps/tsinghua-grid-v1/landmarks/lotus-pavilion-roof.png",
        "foreground_depth_y": 30.8 * TILE_SIZE_PX,
    },
]


def _fill_rect(grid: list[list], x0: int, y0: int, x1: int, y1: int, value: Any) -> None:
    for y in range(y0, y1 + 1):
        for x in range(x0, x1 + 1):
            grid[y][x] = value


def _draw_wall_box(
    collision: list[list[int]],
    walls: list[list[int]],
    arena_grid: list[list[str | None]],
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    wall_gid: int,
    *,
    north_wall_height: int = 1,
) -> None:
    for x in range(x0, x1 + 1):
        for dy in range(north_wall_height):
            collision[y0 + dy][x] = 1
            walls[y0 + dy][x] = wall_gid
            arena_grid[y0 + dy][x] = None
        collision[y1][x] = 1
        walls[y1][x] = wall_gid
        arena_grid[y1][x] = None
    for y in range(y0, y1 + 1):
        for x in (x0, x1):
            collision[y][x] = 1
            walls[y][x] = wall_gid
            arena_grid[y][x] = None


def _draw_wall_line(
    collision: list[list[int]],
    walls: list[list[int]],
    arena_grid: list[list[str | None]],
    coords: list[tuple[int, int]],
    wall_gid: int,
) -> None:
    for x, y in coords:
        collision[y][x] = 1
        walls[y][x] = wall_gid
        arena_grid[y][x] = None


def _open_door(
    collision: list[list[int]],
    walls: list[list[int]],
    ground: list[list[int]],
    arena_grid: list[list[str | None]],
    coords: list[tuple[int, int]],
    arena_id: str,
    floor_gid: int,
    doors_list: list[tuple[int, int]],
) -> None:
    for x, y in coords:
        collision[y][x] = 0
        walls[y][x] = 0
        ground[y][x] = floor_gid
        arena_grid[y][x] = arena_id
        doors_list.append((x, y))


def build_tsinghua_grid_v1() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    collision: list[list[int]] = [[0 for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]
    arena_grid: list[list[str | None]] = [[None for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]
    ground: list[list[int]] = [[GID_GRASS_SPRING for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]
    walls: list[list[int]] = [[0 for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]
    furniture: list[list[int]] = [[0 for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]
    doors: list[tuple[int, int]] = []
    water_mask: list[list[int]] = [[0 for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]
    waterfall_tiles: list[tuple[int, int]] = [(7, 21), (8, 21), (7, 22), (8, 22), (7, 23), (8, 23)]
    fall_mask: list[list[int]] = [[0 for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]
    summer_mask: list[list[int]] = [[0 for _ in range(WIDTH_TILES)] for _ in range(HEIGHT_TILES)]

    # 1. Default outdoor arenas
    _fill_rect(arena_grid, 1, 1, 82, 41, "great-lawn-plaza")
    _fill_rect(arena_grid, 1, 42, 82, 54, "second-gate-ginkgo")
    _fill_rect(arena_grid, 1, 20, 27, 40, "shuimu-lotus-pond")

    # Unified early-autumn atmosphere: predominantly lush green + organic golden-amber ginkgo
    # belt sweeping continuously across South Campus with natural wavy edges!
    for y in range(1, HEIGHT_TILES - 1):
        for x in range(1, WIDTH_TILES - 1):
            wave = 1.6 * math.sin(x * 0.23) + 0.9 * math.cos(x * 0.41)
            if 20 <= x <= 57 and y >= int(42 + wave):
                fall_mask[y][x] = 1
                ground[y][x] = GID_GRASS_FALL
            elif x <= 21 and y >= int(41 + 0.8 * math.sin(x * 0.4)):
                fall_mask[y][x] = 1
                ground[y][x] = GID_GRASS_FALL
            elif x >= 55 and y >= int(41 + 0.7 * math.cos(x * 0.35)):
                fall_mask[y][x] = 1
                ground[y][x] = GID_GRASS_FALL
            meadow = math.sin(x * 0.27 + 0.6) * math.cos(y * 0.31 - 0.4) + 0.45 * math.sin((x + y) * 0.19)
            if fall_mask[y][x] == 0 and meadow > 0.32:
                summer_mask[y][x] = 1

    # 2. Main campus avenues with organic chamfered corners & central octagonal plaza hub (破形!)
    _fill_rect(ground, 40, 18, 43, 54, GID_PATH_AXIS)       # Grand N-S ceremonial axis
    _fill_rect(ground, 37, 45, 46, 52, GID_PATH_AXIS)       # Second Gate ceremonial forecourt
    _fill_rect(ground, 36, 19, 47, 21, GID_PATH_AXIS)       # Auditorium front plaza
    _fill_rect(ground, 2, 19, 54, 20, GID_PATH_COBBLE)      # North cross avenue
    _fill_rect(ground, 26, 29, 56, 30, GID_PATH_COBBLE)     # Mid cross avenue (Pond <-> Lawn <-> Canteen)
    _fill_rect(ground, 3, 40, 81, 41, GID_PATH_COBBLE)      # South cross avenue
    _fill_rect(ground, 28, 19, 29, 41, GID_PATH_COBBLE)     # West lawn promenade
    _fill_rect(ground, 54, 10, 55, 41, GID_PATH_COBBLE)     # East lawn promenade
    _fill_rect(ground, 54, 26, 81, 27, GID_PATH_COBBLE)     # Path between Dorm & Canteen
    _fill_rect(ground, 21, 46, 56, 48, GID_PATH_COBBLE)     # Extended continuous Ginkgo Avenue!
    _fill_rect(ground, 21, 41, 22, 48, GID_PATH_COBBLE)     # East lane beside Zhaolan Courtyard
    _fill_rect(ground, 26, 41, 27, 47, GID_PATH_COBBLE)     # Connector Ginkgo -> Pond south
    _fill_rect(ground, 54, 41, 55, 48, GID_PATH_COBBLE)     # East connector -> Xuetang west entrance

    # Break rigid square intersections with rounded octagonal Central Plaza & chamfered road corners!
    for y in range(27, 33):
        for x in range(38, 46):
            if abs(x - 41.5) + abs(y - 29.5) <= 4.5:
                ground[y][x] = GID_PATH_AXIS
    # Chamfer sharp 90-degree Great Lawn & Ginkgo avenue corners into graceful diagonal plaza landings
    for cx, cy in [
        (30, 21), (31, 21), (30, 22), (53, 21), (52, 21), (53, 22),
        (30, 28), (30, 31), (53, 28), (53, 31),
        (30, 39), (31, 39), (53, 39), (52, 39),
        (39, 39), (44, 39), (39, 22), (44, 22),
        (23, 42), (25, 42), (23, 45), (53, 42), (53, 45),
        (36, 45), (47, 45), (36, 49), (47, 49),
    ]:
        ground[cy][cx] = GID_PATH_COBBLE

    # Outer perimeter hedge wall
    _draw_wall_box(collision, walls, arena_grid, 0, 0, WIDTH_TILES - 1, HEIGHT_TILES - 1, GID_WALL_HEDGE)

    # ------------------------------------------------------------------
    # 3. Lotus Pond / Shuimu Tsinghua (W: x=2..27, y=20..39)
    # ------------------------------------------------------------------
    for y in range(23, 39):
        for x in range(4, 25):
            dx = (x - 14.2) / 10.2
            dy = (y - 30.5) / 7.8
            bay = 0.08 * math.sin(x * 0.55) + 0.06 * math.cos(y * 0.65)
            if dx * dx + dy * dy <= 1.0 + bay:
                water_mask[y][x] = 1
                ground[y][x] = GID_WATER_POND
                collision[y][x] = 1
                arena_grid[y][x] = "shuimu-lotus-pond"

    # NW Cliff & Full-Channel Dynamic Waterfall (x=6..9, y=21..24)
    for y in (21, 22, 23):
        for x in range(6, 10):
            collision[y][x] = 1
            arena_grid[y][x] = "shuimu-lotus-pond"
    for x in (7, 8):
        for y in (21, 22, 23, 24):
            water_mask[y][x] = 1
            ground[y][x] = GID_WATER_POND
            collision[y][x] = 1

    # Central pond island (x=11..17, y=26..32)
    for y in range(26, 33):
        for x in range(11, 18):
            if (x in (11, 17)) and (y in (26, 32)):
                continue
            water_mask[y][x] = 0
            ground[y][x] = GID_GRASS_SPRING
            collision[y][x] = 0
            arena_grid[y][x] = "shuimu-lotus-pond"
    _fill_rect(ground, 12, 27, 16, 31, GID_PATH_AXIS)
    for x, y in [(12, 28), (13, 27), (14, 27), (15, 27), (16, 28), (12, 29), (16, 29)]:
        collision[y][x] = 1

    # East Stone Bridge & North/South Wooden Boardwalks
    for y in (29, 30):
        for x in range(18, 26):
            water_mask[y][x] = 1 if x <= 23 else water_mask[y][x]
            ground[y][x] = GID_BRIDGE_STONE
            collision[y][x] = 0
            arena_grid[y][x] = "shuimu-lotus-pond"
    for y in range(32, 40):
        for x in (13, 14):
            ground[y][x] = GID_BRIDGE_WOOD
            collision[y][x] = 0
            arena_grid[y][x] = "shuimu-lotus-pond"
    for y in range(21, 27):
        for x in (13, 14):
            ground[y][x] = GID_BRIDGE_WOOD
            collision[y][x] = 0
            arena_grid[y][x] = "shuimu-lotus-pond"
    # West lakeside promenade + waterfall viewing terrace + shore bench pad
    for y in range(20, 40):
        for x in (2, 3):
            ground[y][x] = GID_PATH_COBBLE
            collision[y][x] = 0
            water_mask[y][x] = 0
            arena_grid[y][x] = "shuimu-lotus-pond"
    for x in (4, 5):
        for y in (22, 23, 24, 29, 30, 31):
            water_mask[y][x] = 0
            ground[y][x] = GID_PATH_COBBLE
            collision[y][x] = 0
            arena_grid[y][x] = "shuimu-lotus-pond"

    for x, y in [(7, 26), (9, 27), (7, 34), (10, 35), (18, 25), (21, 26), (19, 34), (22, 33)]:
        if water_mask[y][x] == 1 and collision[y][x] == 1:
            ground[y][x] = GID_WATER_LILY

    # ------------------------------------------------------------------
    # 4. Old Library (NW: stepped two-wing silhouette! Hall x=2..20 y=2..18, Carrel x=20..27 y=4..18)
    # ------------------------------------------------------------------
    _fill_rect(ground, 3, 4, 19, 8, GID_FLOOR_PARQUET)    # 2F Mezzanine
    _fill_rect(ground, 3, 9, 19, 17, GID_FLOOR_OAK)       # 1F Reading Hall
    _fill_rect(ground, 21, 6, 26, 17, GID_FLOOR_STONE)    # Stepped Quiet Carrel (recessed 2 tiles on north!)
    _fill_rect(arena_grid, 3, 4, 19, 17, "old-library-hall")
    _fill_rect(arena_grid, 21, 6, 26, 17, "old-library-carrel")
    _draw_wall_box(collision, walls, arena_grid, 2, 2, 20, 18, GID_WALL_REDBRICK, north_wall_height=2)
    _draw_wall_box(collision, walls, arena_grid, 20, 4, 27, 18, GID_WALL_REDBRICK, north_wall_height=2)
    # Keep shared partition column x=20 wood between rooms (y=6..17)
    _draw_wall_line(collision, walls, arena_grid, [(20, y) for y in range(6, 18)], GID_WALL_WOOD)
    _open_door(collision, walls, ground, arena_grid, [(11, 18), (12, 18)], "great-lawn-plaza", GID_PATH_COBBLE, doors)
    _open_door(collision, walls, ground, arena_grid, [(20, 12), (20, 13)], "old-library-hall", GID_FLOOR_OAK, doors)
    # 2-Level Mezzanine balcony guardrail (x=6..16, y=9) leaving wall-flush 3-tile stairs at x=3..5 and x=17..19!
    for x in range(6, 17):
        collision[9][x] = 1
        furniture[9][x] = GID_WALL_WOOD
    for x in (7, 8, 14, 15):
        collision[10][x] = 1
        furniture[10][x] = GID_PROP_DESK
    for x, y in [
        (3, 4), (4, 4), (8, 4), (9, 4), (13, 4), (14, 4), (18, 4), (19, 4),
        *table_tiles("old-lib-desks"),
        (3, 14), (5, 16),
        # Stepped Carrel (y=6..17): north shelf + 3 individual study desks + east shelf
        (21, 6), (22, 6),
        *table_tiles("old-lib-carrel-desks"),
        (25, 9), (25, 10),
    ]:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_DESK

    # ------------------------------------------------------------------
    # 5. Grand Auditorium (N-Center: landmark dome y=0..8, indoor hall y=8..18 -> ZERO overlap!)
    #    Ceremonial marble plaza (x=35..48, y=2..7, chamfered outer corners) grounding the landmark!
    #    Stepped Beaux-Arts wings: central hall x=34..49 y=8..18, side wings x=31..34 & 49..52 y=10..18!
    # ------------------------------------------------------------------
    for y in range(1, 8):
        for x in range(35, 49):
            collision[y][x] = 1
            arena_grid[y][x] = None
    # Pave stately marble stone plaza (same GID_PATH_AXIS as Second Gate & Lotus Pavilion!) under & around Grand Auditorium!
    for y in range(2, 8):
        for x in range(35, 49):
            if (x in (35, 48)) and y == 2:
                continue
            ground[y][x] = GID_PATH_AXIS
    _fill_rect(ground, 35, 10, 48, 17, GID_FLOOR_PARQUET)
    _fill_rect(ground, 32, 12, 35, 17, GID_FLOOR_PARQUET)
    _fill_rect(ground, 48, 12, 51, 17, GID_FLOOR_PARQUET)
    _fill_rect(arena_grid, 35, 10, 48, 17, "auditorium-hall")
    _fill_rect(arena_grid, 32, 12, 35, 17, "auditorium-hall")
    _fill_rect(arena_grid, 48, 12, 51, 17, "auditorium-hall")
    # Draw stepped Beaux-Arts exterior walls cleanly (no internal divider walls!)
    _draw_wall_line(collision, walls, arena_grid, [(x, y) for x in range(34, 50) for y in (8, 9)], GID_WALL_REDBRICK)
    _draw_wall_line(collision, walls, arena_grid, [(x, y) for x in range(31, 35) for y in (10, 11)], GID_WALL_REDBRICK)
    _draw_wall_line(collision, walls, arena_grid, [(x, y) for x in range(49, 53) for y in (10, 11)], GID_WALL_REDBRICK)
    _draw_wall_line(collision, walls, arena_grid, [(31, y) for y in range(10, 19)] + [(52, y) for y in range(10, 19)], GID_WALL_REDBRICK)
    _draw_wall_line(collision, walls, arena_grid, [(x, 18) for x in range(31, 53)], GID_WALL_REDBRICK)
    _open_door(collision, walls, ground, arena_grid, [(41, 18), (42, 18)], "great-lawn-plaza", GID_PATH_AXIS, doors)
    # Stage podium (y=10), fireplace hearth in W wing (y=12), and 2 crisp audience rows (y=13 & y=15, zero bottom clip!)
    for x, y in [
        (40, 10), (41, 10), (42, 10), (43, 10),
        (32, 12), (33, 12),
    ]:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_DESK

    # ------------------------------------------------------------------
    # 6. Zijing Student Dormitory (NE single building: x=55..81, y=1..25 + protruding lobby porch y=25..26!)
    # ------------------------------------------------------------------
    _fill_rect(ground, 56, 3, 80, 24, GID_FLOOR_OAK)
    _fill_rect(ground, 56, 3, 63, 8, GID_FLOOR_OAK)          # 301
    _fill_rect(ground, 65, 3, 72, 8, GID_FLOOR_PARQUET)      # 302
    _fill_rect(ground, 74, 3, 80, 8, GID_FLOOR_WALNUT)       # 303
    _fill_rect(ground, 56, 14, 62, 17, GID_FLOOR_WALNUT)     # 201
    _fill_rect(ground, 68, 14, 72, 17, GID_FLOOR_PARQUET)    # 202
    _fill_rect(ground, 74, 14, 80, 17, GID_FLOOR_CERAMIC)    # Shared Washroom
    _fill_rect(ground, 56, 20, 62, 24, GID_FLOOR_PARQUET)    # Counselor 101
    _fill_rect(ground, 74, 20, 80, 24, GID_FLOOR_OAK)        # 203
    _fill_rect(ground, 64, 20, 72, 24, GID_FLOOR_STONE)      # Main Lobby

    _fill_rect(arena_grid, 56, 10, 80, 11, "zijing-dorm-hall")
    _fill_rect(arena_grid, 64, 12, 66, 19, "zijing-dorm-hall")
    _fill_rect(arena_grid, 64, 20, 72, 24, "zijing-dorm-hall")
    _fill_rect(arena_grid, 56, 3, 63, 8, "dorm-undergrad-301")
    _fill_rect(arena_grid, 65, 3, 72, 8, "dorm-undergrad-302")
    _fill_rect(arena_grid, 74, 3, 80, 8, "dorm-undergrad-303")
    _fill_rect(arena_grid, 56, 14, 62, 17, "dorm-grad-201")
    _fill_rect(arena_grid, 68, 14, 72, 17, "dorm-grad-202")
    _fill_rect(arena_grid, 74, 14, 80, 17, "zijing-washroom")
    _fill_rect(arena_grid, 56, 20, 62, 24, "dorm-counselor-101")
    _fill_rect(arena_grid, 74, 20, 80, 24, "dorm-grad-203")

    _draw_wall_box(collision, walls, arena_grid, 55, 1, 81, 25, GID_WALL_CREAM, north_wall_height=2)
    _draw_wall_line(collision, walls, arena_grid, [(x, 9) for x in range(56, 81)], GID_WALL_WOOD)
    _draw_wall_line(collision, walls, arena_grid, [(64, y) for y in range(3, 9)], GID_WALL_WOOD)
    _draw_wall_line(collision, walls, arena_grid, [(73, y) for y in range(3, 9)], GID_WALL_WOOD)
    for yw in (12, 13):
        _draw_wall_line(
            collision, walls, arena_grid,
            [(x, yw) for x in range(56, 64)] + [(x, yw) for x in range(67, 81)],
            GID_WALL_CREAM,
        )
    for yw in (18, 19):
        _draw_wall_line(
            collision, walls, arena_grid,
            [(x, yw) for x in range(56, 64)] + [(x, yw) for x in range(67, 81)],
            GID_WALL_CREAM,
        )
    _draw_wall_line(collision, walls, arena_grid, [(63, y) for y in range(12, 25)], GID_WALL_WOOD)
    _draw_wall_line(collision, walls, arena_grid, [(67, y) for y in range(12, 20)], GID_WALL_WOOD)
    _draw_wall_line(collision, walls, arena_grid, [(73, y) for y in range(12, 25)], GID_WALL_WOOD)

    # Doors
    _open_door(collision, walls, ground, arena_grid, [(67, 25), (68, 25)], "great-lawn-plaza", GID_PATH_COBBLE, doors)
    _open_door(collision, walls, ground, arena_grid, [(55, 10), (55, 11)], "great-lawn-plaza", GID_PATH_COBBLE, doors)
    _open_door(collision, walls, ground, arena_grid, [(59, 9), (60, 9)], "zijing-dorm-hall", GID_FLOOR_OAK, doors)
    _open_door(collision, walls, ground, arena_grid, [(68, 9), (69, 9)], "zijing-dorm-hall", GID_FLOOR_OAK, doors)
    _open_door(collision, walls, ground, arena_grid, [(77, 9)], "zijing-dorm-hall", GID_FLOOR_OAK, doors)
    _open_door(collision, walls, ground, arena_grid, [(59, 12), (59, 13)], "zijing-dorm-hall", GID_FLOOR_OAK, doors)
    _open_door(collision, walls, ground, arena_grid, [(70, 12), (70, 13)], "zijing-dorm-hall", GID_FLOOR_OAK, doors)
    _open_door(collision, walls, ground, arena_grid, [(77, 12), (77, 13)], "zijing-dorm-hall", GID_FLOOR_CERAMIC, doors)
    _open_door(collision, walls, ground, arena_grid, [(63, 22)], "zijing-dorm-hall", GID_FLOOR_STONE, doors)
    _open_door(collision, walls, ground, arena_grid, [(73, 22)], "zijing-dorm-hall", GID_FLOOR_STONE, doors)

    dorm_desks = [
        *table_tiles("dorm-301-desk"),
        *table_tiles("dorm-302-desk"),
        *table_tiles("dorm-303-desk"),
        (61, 14), (61, 16), (60, 16),
        (68, 16), (69, 16),
        (74, 20), (75, 23), (76, 23),
        (58, 24), (59, 24),
        (69, 21), (64, 23),
    ]
    for x, y in dorm_desks:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_DESK

    for x, y in [(74, 14), (75, 14), (79, 14), (80, 14), (74, 16), (75, 16), (74, 17), (80, 16), (80, 17)]:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_SINK

    # ------------------------------------------------------------------
    # 7. Zijing Canteen & Stepped Coffee Corner Annex (Dining y=28..39, Coffee y=29..39!)
    # ------------------------------------------------------------------
    _fill_rect(ground, 58, 30, 71, 38, GID_FLOOR_CHECKER)
    _fill_rect(ground, 73, 31, 80, 38, GID_FLOOR_STONE)
    _fill_rect(arena_grid, 58, 30, 71, 38, "zijing-dining-hall")
    _fill_rect(arena_grid, 73, 31, 80, 38, "zijing-coffee-corner")
    _draw_wall_box(collision, walls, arena_grid, 57, 28, 72, 39, GID_WALL_CREAM, north_wall_height=2)
    _draw_wall_box(collision, walls, arena_grid, 72, 29, 81, 39, GID_WALL_CREAM, north_wall_height=2)
    _draw_wall_line(collision, walls, arena_grid, [(72, y) for y in range(31, 39)], GID_WALL_WOOD)
    _open_door(collision, walls, ground, arena_grid, [(57, 34), (57, 35)], "great-lawn-plaza", GID_PATH_COBBLE, doors)
    _open_door(collision, walls, ground, arena_grid, [(64, 39), (65, 39)], "great-lawn-plaza", GID_PATH_COBBLE, doors)
    _open_door(collision, walls, ground, arena_grid, [(72, 34), (72, 35)], "zijing-dining-hall", GID_FLOOR_CHECKER, doors)
    _open_door(collision, walls, ground, arena_grid, [(76, 39)], "great-lawn-plaza", GID_PATH_COBBLE, doors)

    for x, y in [
        (59, 30), (60, 30), (62, 30), (63, 30), (66, 30), (67, 30), (70, 30),
        (58, 32), (59, 32), (60, 32), (61, 32), (62, 32), (63, 32),
        (64, 32), (65, 32), (66, 32), (67, 32), (68, 32), (69, 32),
        *table_tiles("canteen-dining-tables"),
    ]:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_FOOD_TABLE
    # Stepped Coffee Corner L-bar (y=32..33) + green sofa + gramophone + coffee table
    for x, y in [
        (74, 31), (73, 32),  # coffee barrels
        (75, 32), (76, 32), (77, 32), (78, 32), (79, 32), (79, 33),
        (77, 36), (79, 37),
    ]:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_DESK

    # ------------------------------------------------------------------
    # 8. Tsinghua Xuetang (SE: stepped asymmetric wing! Classroom x=56..72 y=42..53, Seminar x=72..80 y=43..53)
    # ------------------------------------------------------------------
    _fill_rect(ground, 57, 44, 71, 52, GID_FLOOR_OAK)
    _fill_rect(ground, 73, 45, 79, 52, GID_FLOOR_STONE)
    _fill_rect(arena_grid, 57, 44, 71, 52, "xuetang-classroom")
    _fill_rect(arena_grid, 73, 45, 79, 52, "xuetang-seminar")
    _draw_wall_box(collision, walls, arena_grid, 56, 42, 72, 53, GID_WALL_REDBRICK, north_wall_height=2)
    _draw_wall_box(collision, walls, arena_grid, 72, 43, 80, 53, GID_WALL_REDBRICK, north_wall_height=2)
    _draw_wall_line(collision, walls, arena_grid, [(72, y) for y in range(45, 53)], GID_WALL_WOOD)
    _open_door(collision, walls, ground, arena_grid, [(69, 42), (69, 43)], "great-lawn-plaza", GID_PATH_COBBLE, doors)
    _open_door(collision, walls, ground, arena_grid, [(56, 47), (56, 48)], "second-gate-ginkgo", GID_PATH_COBBLE, doors)
    _open_door(collision, walls, ground, arena_grid, [(72, 47), (72, 48)], "xuetang-classroom", GID_FLOOR_OAK, doors)
    for x, y in [(63, 44), (64, 44), (57, 44), (57, 45)]:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_CHALKBOARD
    for x, y in [
        *table_tiles("xuetang-desks"),
        (71, 44),  # grandfather clock
        (73, 45), (78, 45), (79, 45),
        *table_tiles("xuetang-seminar-table"),
    ]:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_DESK

    # ------------------------------------------------------------------
    # 9. Zhaolan Courtyard (SW Standalone Faculty Dorm — traditional projecting central gatehouse!)
    #    Wings x=2..9 & x=13..20 sit at y=43..53; central gatehouse vestibule x=9..13 projects north to y=42..53!
    # ------------------------------------------------------------------
    _fill_rect(ground, 3, 45, 8, 52, GID_FLOOR_WALNUT)
    _fill_rect(ground, 10, 44, 12, 52, GID_FLOOR_STONE)
    _fill_rect(ground, 14, 45, 19, 52, GID_FLOOR_PARQUET)
    _fill_rect(ground, 3, 45, 5, 47, GID_FLOOR_CERAMIC)
    _fill_rect(ground, 17, 45, 19, 47, GID_FLOOR_CERAMIC)

    _fill_rect(arena_grid, 3, 45, 8, 52, "zhaolan-prof-1")
    _fill_rect(arena_grid, 10, 44, 12, 52, "zhaolan-hall")
    _fill_rect(arena_grid, 14, 45, 19, 52, "zhaolan-prof-2")

    _draw_wall_box(collision, walls, arena_grid, 2, 43, 9, 53, GID_WALL_REDBRICK, north_wall_height=2)
    _draw_wall_box(collision, walls, arena_grid, 13, 43, 20, 53, GID_WALL_REDBRICK, north_wall_height=2)
    _draw_wall_box(collision, walls, arena_grid, 9, 42, 13, 53, GID_WALL_REDBRICK, north_wall_height=2)
    _draw_wall_line(collision, walls, arena_grid, [(9, y) for y in range(45, 53)], GID_WALL_WOOD)
    _draw_wall_line(collision, walls, arena_grid, [(13, y) for y in range(45, 53)], GID_WALL_WOOD)
    # Compact ensuite light partitions (doorways at (4, 47) & (18, 47))
    for x, y in [(3, 47), (5, 47), (5, 46), (5, 45), (17, 45), (17, 46), (17, 47), (19, 47)]:
        collision[y][x] = 1
        walls[y][x] = GID_WALL_WOOD
        arena_grid[y][x] = "zhaolan-prof-1" if x < 10 else "zhaolan-prof-2"

    _open_door(collision, walls, ground, arena_grid, [(11, 42), (11, 43)], "second-gate-ginkgo", GID_PATH_COBBLE, doors)
    _open_door(collision, walls, ground, arena_grid, [(9, 48)], "zhaolan-hall", GID_FLOOR_STONE, doors)
    _open_door(collision, walls, ground, arena_grid, [(13, 48)], "zhaolan-hall", GID_FLOOR_STONE, doors)

    for x, y in [(3, 45), (19, 45)]:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_SINK
    for x, y in [
        (8, 45), (6, 46), (7, 46), (6, 51), (7, 51),
        (14, 45), (15, 46), (16, 46), (14, 51), (15, 51),
        (11, 51),
    ]:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_DESK

    # ------------------------------------------------------------------
    # 10. Second Gate Piers (x=37..46, y=45..50; hollow arch x=41..42 walkable!)
    # ------------------------------------------------------------------
    for y in (49, 50):
        for x in (37, 38, 39, 40, 43, 44, 45, 46):
            collision[y][x] = 1

    # ------------------------------------------------------------------
    # 11. Scenic Trees & Plaza Props — STRICT ZERO-FLOAT VALIDATION!
    #     Every tree trunk MUST be strictly on grass with a 1-tile clearance from
    #     roads, building walls, and landmarks so ZERO trees float onto walls/roads!
    # ------------------------------------------------------------------
    green_trees = [
        (31, 4), (33, 6), (51, 6),
        (32, 24), (33, 36), (50, 23), (51, 35),
        (24, 23), (24, 37), (4, 37), (26, 25),
        (36, 24), (45, 36), (33, 27),
    ]
    pine_trees = [
        (29, 4), (52, 4), (29, 13), (24, 2), (26, 2),
        (10, 22), (18, 22), (25, 22),
        (31, 34), (51, 27), (49, 37), (37, 36),
    ]
    ginkgo_trees = [
        (24, 44), (30, 44), (34, 44), (49, 44), (51, 44),
        (24, 51), (28, 51), (32, 51), (34, 52), (49, 52), (52, 51),
        # Soft early-autumn orange accents sprinkled into green Great Lawn & Pond
        (35, 37), (46, 37), (26, 36), (51, 19),
    ]

    # Auto-validate EVERY tree strictly against roads, building walls, water & landmarks!
    def _is_tree_safe(tx: int, ty: int) -> bool:
        if not (2 <= tx <= WIDTH_TILES - 3 and 2 <= ty <= HEIGHT_TILES - 3):
            return False
        if ground[ty][tx] not in (GID_GRASS_SPRING, GID_GRASS_FALL):
            return False
        if collision[ty][tx] != 0 or water_mask[ty][tx] != 0:
            return False
        # Trunk & canopy clearance: must NOT touch any wall, road, or landmark footprint!
        for dy in (-1, 0):
            for dx in (-1, 0, 1):
                nx, ny = tx + dx, ty + dy
                if walls[ny][nx] not in (0, GID_WALL_HEDGE):
                    return False
                if ground[ny][nx] in (GID_PATH_COBBLE, GID_PATH_AXIS):
                    return False
                if ground[ny][nx] >= GID_FLOOR_OAK:
                    return False
        # Never overlap landmark rectangles!
        for lm in LANDMARK_SPECS:
            if (
                lm["tile_x"] - 1 <= tx <= lm["tile_x"] + lm["width_tiles"]
                and lm["tile_y"] <= ty <= lm["tile_y"] + lm["height_tiles"]
            ):
                return False
        return True

    green_trees = [pt for pt in green_trees if _is_tree_safe(*pt)]
    pine_trees = [pt for pt in pine_trees if _is_tree_safe(*pt)]
    ginkgo_trees = [pt for pt in ginkgo_trees if _is_tree_safe(*pt)]

    for x, y in green_trees + pine_trees:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_TREE_GREEN
    for x, y in ginkgo_trees:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_TREE_GINKGO

    # Great Lawn noticeboard & twin stone-rail bench props
    for x, y in [(47, 24), (48, 24), *table_tiles("plaza-benches")]:
        collision[y][x] = 1
        furniture[y][x] = GID_PROP_DESK

    # Only headboards block movement. Body tiles come from the same slots as Hana.
    for loc_id, _, _, _, _, coords, *_ in SPOT_SPECS:
        if loc_id.endswith(("-bed", "-beds")):
            for x, y in coords:
                hx, hy = bed_head(x, y)
                collision[hy][hx] = 1
                furniture[hy][hx] = GID_PROP_BED

    # ------------------------------------------------------------------
    # Build spots & run strict invariant assertions (all 54 spots + 259 slots)
    # ------------------------------------------------------------------
    spots: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_global_slots: dict[tuple[int, int], str] = {}
    for location_id, name, sector_id, arena_id, object_name, slot_coords, tags, info_text in SPOT_SPECS:
        assert location_id not in seen_ids, f"Duplicate spot id {location_id}"
        assert len(slot_coords) >= 1, f"Spot {location_id} must define at least 1 slot"
        seen_ids.add(location_id)
        slots = []
        for index, (sx, sy) in enumerate(slot_coords):
            assert 0 <= sx < WIDTH_TILES and 0 <= sy < HEIGHT_TILES, f"Spot {location_id} slot ({sx},{sy}) OOB"
            assert collision[sy][sx] == 0, f"Spot {location_id} slot ({sx},{sy}) is blocked!"
            assert arena_grid[sy][sx] == arena_id, (
                f"Spot {location_id} arena mismatch at ({sx},{sy}): expected {arena_id}, got {arena_grid[sy][sx]}"
            )
            assert (sx, sy) not in seen_global_slots, (
                f"Spot {location_id} slot ({sx},{sy}) overlaps {seen_global_slots[(sx, sy)]}"
            )
            seen_global_slots[(sx, sy)] = location_id
            kind, facing = slot_use(location_id, index, sx, sy)
            slots.append({"x": sx, "y": sy, "kind": kind, "facing": facing})
            if kind in USE_GIDS:
                assert furniture[sy][sx] == 0, f"Occupied seat at {sx},{sy}"
                furniture[sy][sx] = USE_GIDS[kind]

        tx, ty = slot_coords[0]
        spot_entry: dict[str, Any] = {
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
            "capacity": len(slot_coords),
            "default_tags": tags,
            "slots": slots,
        }
        if info_text is not None:
            spot_entry["info_text"] = info_text
        spots.append(spot_entry)

    # Flood only through ordinary tiles. Endpoints may touch, but cannot bridge components.
    endpoints = {(s["x"], s["y"]) for spot in spots for s in spot["slots"] if s["kind"] in USE_GIDS}
    assert len(spots) == 54 and len(seen_global_slots) == 259 and len(endpoints) == 129
    origin = next(pt for pt in seen_global_slots if pt not in endpoints)
    visited = {origin}
    queue = deque([origin])
    while queue:
        cx, cy = queue.popleft()
        for nx, ny in ((cx, cy - 1), (cx, cy + 1), (cx - 1, cy), (cx + 1, cy)):
            if 0 <= nx < WIDTH_TILES and 0 <= ny < HEIGHT_TILES and not collision[ny][nx] and (nx, ny) not in visited:
                visited.add((nx, ny))
                if (nx, ny) not in endpoints:
                    queue.append((nx, ny))
    assert not seen_global_slots.keys() - visited, f"Unreachable slots: {seen_global_slots.keys() - visited}"

    spot_by_id = {s["location_id"]: s for s in spots}
    aud_x = spot_by_id["auditorium-stage"]["tile"]["x"]
    lawn_x = spot_by_id["great-lawn-center"]["tile"]["x"]
    gate_x = spot_by_id["second-gate-arch"]["tile"]["x"]
    assert abs(aud_x - lawn_x) <= 1 and abs(gate_x - lawn_x) <= 1, (
        f"Vertical axis misaligned: aud={aud_x}, lawn={lawn_x}, gate={gate_x}"
    )

    prof_t = spot_by_id["zhaolan-prof-1-study"]["tile"]
    dorm_t = spot_by_id["dorm-301-desk"]["tile"]
    dist = math.hypot(dorm_t["x"] - prof_t["x"], dorm_t["y"] - prof_t["y"])
    assert dist > 50.0, f"Zhaolan Courtyard too close to Zijing Dorm: {dist:.1f} tiles"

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

    collision_layer_data = [GID_COLLISION_BLOCK if cell else 0 for row in collision for cell in row]

    tiled_map = {
        "compressionlevel": -1,
        "height": HEIGHT_TILES,
        "infinite": False,
        "layers": [
            {
                "id": 1, "name": "ground", "type": "tilelayer", "visible": True, "opacity": 1,
                "x": 0, "y": 0, "width": WIDTH_TILES, "height": HEIGHT_TILES, "data": _flatten(ground),
            },
            {
                "id": 2, "name": "walls", "type": "tilelayer", "visible": True, "opacity": 1,
                "x": 0, "y": 0, "width": WIDTH_TILES, "height": HEIGHT_TILES, "data": _flatten(walls),
            },
            {
                "id": 3, "name": "furniture", "type": "tilelayer", "visible": True, "opacity": 1,
                "x": 0, "y": 0, "width": WIDTH_TILES, "height": HEIGHT_TILES, "data": _flatten(furniture),
            },
            {
                "id": 4, "name": "collision", "type": "tilelayer", "visible": False, "opacity": 0.4,
                "x": 0, "y": 0, "width": WIDTH_TILES, "height": HEIGHT_TILES, "data": collision_layer_data,
            },
            {
                "id": 5, "name": "spots", "type": "objectgroup", "draworder": "topdown",
                "visible": True, "opacity": 1, "x": 0, "y": 0,
                "objects": [
                    {
                        "id": idx + 1,
                        "name": spot["location_id"],
                        "type": spot["arena_id"],
                        "point": True,
                        "x": spot["position"]["x"],
                        "y": spot["position"]["y"],
                        "width": 0, "height": 0, "rotation": 0, "visible": True,
                        "properties": [
                            {"name": "display_name", "type": "string", "value": spot["name"]},
                            {"name": "sector_id", "type": "string", "value": spot["sector_id"]},
                            {"name": "arena_id", "type": "string", "value": spot["arena_id"]},
                            {"name": "object_name", "type": "string", "value": spot["object_name"]},
                            {"name": "tile_x", "type": "int", "value": spot["tile"]["x"]},
                            {"name": "tile_y", "type": "int", "value": spot["tile"]["y"]},
                            {"name": "slots", "type": "string", "value": json.dumps(spot["slots"], separators=(",", ":"))},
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
                "name": "tsinghua-procedural-v1",
                "tilewidth": TILE_SIZE_PX,
                "tileheight": TILE_SIZE_PX,
                "tilecount": TILESET_TILE_COUNT,
                "columns": TILESET_COLUMNS,
                "margin": 0,
                "spacing": 0,
            }
        ],
        "tilewidth": TILE_SIZE_PX,
        "type": "map",
        "version": "1.10",
        "width": WIDTH_TILES,
        "properties": [
            {"name": "map_id", "type": "string", "value": MAP_ID},
            {"name": "manifest_version", "type": "int", "value": MAP_VERSION},
            {"name": "license", "type": "string", "value": "Project-original CC0/MIT Tsinghua campus layout"},
        ],
    }

    blueprint = {
        "ground": ground,
        "walls": walls,
        "furniture": furniture,
        "collision": collision,
        "arena_grid": arena_grid,
        "water_mask": water_mask,
        "waterfall_tiles": waterfall_tiles,
        "fall_mask": fall_mask,
        "summer_mask": summer_mask,
        "doors": doors,
        "green_trees": green_trees,
        "pine_trees": pine_trees,
        "ginkgo_trees": ginkgo_trees,
        "landmarks": LANDMARK_SPECS,
        "spots": spots,
        "zhaolan_to_dorm_tiles": round(dist, 1),
    }
    return manifest, tiled_map, blueprint


def build_opensource_tileset_png(out_path: Path) -> None:
    """Generate a 100% project-original 30-tile (10x3 of 32x32) Tsinghua fallback tileset."""
    rows = math.ceil(TILESET_TILE_COUNT / TILESET_COLUMNS)
    im = Image.new("RGBA", (TILESET_COLUMNS * TILE_SIZE_PX, rows * TILE_SIZE_PX), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    def box(gid: int) -> tuple[int, int]:
        idx = gid - 1
        return (idx % TILESET_COLUMNS) * TILE_SIZE_PX, (idx // TILESET_COLUMNS) * TILE_SIZE_PX

    def fill_tile(gid: int, color: tuple[int, int, int, int]) -> tuple[int, int]:
        ox, oy = box(gid)
        d.rectangle([ox, oy, ox + 31, oy + 31], fill=color)
        return ox, oy

    ox, oy = fill_tile(GID_GRASS_SPRING, (130, 184, 108, 255))
    for gx, gy in [(5, 7), (19, 5), (12, 21), (25, 23)]:
        d.rectangle([ox + gx, oy + gy, ox + gx + 3, oy + gy + 1], fill=(104, 156, 86, 255))
        d.rectangle([ox + gx + 1, oy + gy - 2, ox + gx + 2, oy + gy], fill=(164, 214, 134, 255))

    ox, oy = fill_tile(GID_GRASS_FALL, (206, 172, 104, 255))
    for gx, gy in [(6, 8), (20, 12), (10, 24), (24, 22)]:
        d.rectangle([ox + gx, oy + gy, ox + gx + 3, oy + gy + 2], fill=(236, 200, 114, 255))
        d.rectangle([ox + gx + 2, oy + gy + 2, ox + gx + 3, oy + gy + 3], fill=(176, 134, 68, 255))

    ox, oy = fill_tile(GID_PATH_COBBLE, (214, 202, 178, 255))
    for y in (0, 16):
        d.line([(ox, oy + y), (ox + 31, oy + y)], fill=(176, 164, 140, 255))
    for px, py in [(15, 0), (7, 16), (23, 16)]:
        d.line([(ox + px, oy + py), (ox + px, oy + py + 15)], fill=(176, 164, 140, 255))

    ox, oy = fill_tile(GID_PATH_AXIS, (228, 222, 210, 255))
    d.rectangle([ox + 1, oy + 1, ox + 30, oy + 30], outline=(196, 188, 174, 255))
    d.line([(ox + 16, oy), (ox + 16, oy + 31)], fill=(196, 188, 174, 255))
    d.line([(ox, oy + 16), (ox + 31, oy + 16)], fill=(196, 188, 174, 255))

    ox, oy = fill_tile(GID_WATER_POND, (82, 162, 198, 255))
    for rx, ry, rw in [(4, 7, 9), (17, 14, 10), (7, 23, 11)]:
        d.rectangle([ox + rx, oy + ry, ox + rx + rw, oy + ry + 1], fill=(138, 208, 234, 255))

    ox, oy = fill_tile(GID_WATER_LILY, (82, 162, 198, 255))
    d.ellipse([ox + 6, oy + 8, ox + 25, oy + 24], fill=(82, 160, 96, 255), outline=(52, 114, 68, 255))
    d.ellipse([ox + 12, oy + 10, ox + 19, oy + 17], fill=(246, 184, 198, 255))

    ox, oy = fill_tile(GID_BRIDGE_STONE, (186, 184, 178, 255))
    d.rectangle([ox, oy, ox + 31, oy + 3], fill=(132, 134, 130, 255))
    d.rectangle([ox, oy + 28, ox + 31, oy + 31], fill=(132, 134, 130, 255))
    for x in (8, 16, 24):
        d.line([(ox + x, oy + 4), (ox + x, oy + 27)], fill=(154, 152, 146, 255))

    ox, oy = fill_tile(GID_BRIDGE_WOOD, (176, 124, 78, 255))
    for y in range(0, 32, 8):
        d.line([(ox, oy + y), (ox + 31, oy + y)], fill=(122, 82, 48, 255))
    d.rectangle([ox, oy, ox + 2, oy + 31], fill=(110, 72, 42, 255))
    d.rectangle([ox + 29, oy, ox + 31, oy + 31], fill=(110, 72, 42, 255))

    for gid, base, line in [
        (GID_FLOOR_OAK, (206, 164, 116, 255), (170, 128, 84, 255)),
        (GID_FLOOR_WALNUT, (164, 120, 84, 255), (124, 88, 60, 255)),
        (GID_FLOOR_PARQUET, (192, 146, 100, 255), (154, 112, 74, 255)),
    ]:
        ox, oy = fill_tile(gid, base)
        for y in range(0, 32, 8):
            d.line([(ox, oy + y), (ox + 31, oy + y)], fill=line)
        d.line([(ox + 15, oy), (ox + 15, oy + 15)], fill=line)
        d.line([(ox + 7, oy + 16), (ox + 7, oy + 31)], fill=line)

    for gid, c1, c2 in [
        (GID_FLOOR_CERAMIC, (232, 240, 242, 255), (212, 224, 228, 255)),
        (GID_FLOOR_CHECKER, (234, 226, 206, 255), (214, 204, 182, 255)),
        (GID_FLOOR_STONE, (218, 212, 198, 255), (198, 192, 178, 255)),
    ]:
        ox, oy = fill_tile(gid, c1)
        d.rectangle([ox + 16, oy, ox + 31, oy + 15], fill=c2)
        d.rectangle([ox, oy + 16, ox + 15, oy + 31], fill=c2)
        d.rectangle([ox, oy, ox + 31, oy + 31], outline=(180, 178, 170, 255))

    for gid, top_c, face_c, seam_c in [
        (GID_WALL_REDBRICK, (112, 54, 48, 255), (168, 86, 70, 255), (120, 58, 48, 255)),
        (GID_WALL_CREAM, (132, 120, 102, 255), (218, 204, 176, 255), (176, 162, 136, 255)),
        (GID_WALL_WOOD, (96, 68, 48, 255), (154, 114, 78, 255), (112, 80, 54, 255)),
    ]:
        ox, oy = fill_tile(gid, top_c)
        d.rectangle([ox, oy + 12, ox + 31, oy + 31], fill=face_c)
        d.line([(ox, oy + 12), (ox + 31, oy + 12)], fill=seam_c)
        d.line([(ox, oy + 22), (ox + 31, oy + 22)], fill=seam_c)
        d.line([(ox + 12, oy + 12), (ox + 12, oy + 22)], fill=seam_c)
        d.line([(ox + 22, oy + 22), (ox + 22, oy + 31)], fill=seam_c)

    ox, oy = fill_tile(GID_WALL_HEDGE, (44, 102, 66, 255))
    for hx, hy in [(2, 4), (16, 2), (8, 14), (20, 16)]:
        d.ellipse([ox + hx, oy + hy, ox + hx + 11, oy + hy + 11], fill=(72, 142, 84, 255))

    ox, oy = box(GID_PROP_DESK)
    d.rectangle([ox + 3, oy + 6, ox + 28, oy + 26], fill=(154, 106, 66, 255), outline=(72, 48, 30, 255))
    d.rectangle([ox + 7, oy + 10, ox + 15, oy + 17], fill=(242, 232, 206, 255))

    ox, oy = box(GID_PROP_BED)
    d.rectangle([ox + 4, oy + 3, ox + 27, oy + 28], fill=(116, 172, 148, 255), outline=(66, 50, 38, 255))
    d.rectangle([ox + 6, oy + 5, ox + 25, oy + 12], fill=(245, 240, 228, 255))

    ox, oy = box(GID_PROP_FOOD_TABLE)
    d.ellipse([ox + 3, oy + 4, ox + 28, oy + 27], fill=(176, 126, 78, 255), outline=(82, 54, 34, 255))
    d.ellipse([ox + 9, oy + 9, ox + 15, oy + 15], fill=(246, 236, 208, 255))
    d.ellipse([ox + 17, oy + 14, ox + 23, oy + 20], fill=(224, 112, 82, 255))

    ox, oy = box(GID_PROP_SOFA)
    d.rectangle([ox + 3, oy + 7, ox + 28, oy + 25], fill=(104, 168, 134, 255), outline=(52, 86, 68, 255))

    ox, oy = box(GID_PROP_TREE_GREEN)
    d.rectangle([ox + 13, oy + 20, ox + 18, oy + 30], fill=(116, 78, 52, 255))
    d.ellipse([ox + 3, oy + 2, ox + 28, oy + 24], fill=(78, 148, 86, 255), outline=(44, 92, 54, 255))

    ox, oy = box(GID_PROP_TREE_GINKGO)
    d.rectangle([ox + 13, oy + 20, ox + 18, oy + 30], fill=(116, 78, 52, 255))
    d.ellipse([ox + 3, oy + 2, ox + 28, oy + 24], fill=(236, 184, 72, 255), outline=(156, 108, 38, 255))

    ox, oy = box(GID_PROP_CHALKBOARD)
    d.rectangle([ox + 2, oy + 6, ox + 29, oy + 25], fill=(48, 84, 70, 255), outline=(120, 84, 52, 255))
    d.line([(ox + 6, oy + 13), (ox + 22, oy + 13)], fill=(232, 238, 228, 255))

    ox, oy = box(GID_PROP_SINK)
    d.rectangle([ox + 4, oy + 6, ox + 27, oy + 25], fill=(236, 244, 246, 255), outline=(96, 120, 128, 255))
    d.ellipse([ox + 9, oy + 10, ox + 22, oy + 21], fill=(176, 214, 226, 255))

    # Warm oak chairs, upholstered auditorium seats and slatted park benches.
    for gid, half_width, cushion, light in [
        (GID_PROP_CHAIR, 9, "#b37445", "#edb46a"),
        (GID_PROP_AUDITORIUM_SEAT, 11, "#9c4140", "#df7860"),
        (GID_PROP_BENCH, 15, "#84634b", "#dba96a"),
    ]:
        ox, oy = box(gid)
        left, right = ox + 16 - half_width, ox + 15 + half_width
        edge = "#503a30"
        d.rectangle((left, oy + 23, right, oy + 29), fill=(56, 39, 30, 72))
        for leg in (left + 1, right - 3):
            d.rectangle((leg, oy + 18, leg + 2, oy + 27), fill=edge)
        d.rectangle((left, oy + 5, right, oy + 16), fill=cushion, outline=edge)
        d.line((left + 1, oy + 6, right - 1, oy + 6), fill=light)
        d.rectangle((left, oy + 15, right, oy + 23), fill=light, outline=edge)
        d.line((left + 1, oy + 22, right - 1, oy + 22), fill=cushion)
        if gid == GID_PROP_BENCH:
            for row in (10, 19):
                d.line((left + 1, oy + row, right - 1, oy + row), fill=edge)

    ox, oy = box(GID_COLLISION_BLOCK)
    d.rectangle([ox + 2, oy + 2, ox + 29, oy + 29], fill=(215, 62, 62, 75), outline=(215, 62, 62, 160))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    im.save(out_path)


def render_arena_topology_png(manifest: dict[str, Any], blueprint: dict[str, Any], out_path: Path) -> None:
    """Render high-res colored arena_id topology diagram for Phase A Visual Gate."""
    cell = 20
    map_w = WIDTH_TILES * cell
    map_h = HEIGHT_TILES * cell
    legend_w = 580
    im = Image.new("RGBA", (map_w + legend_w, map_h + 64), (20, 24, 30, 255))
    d = ImageDraw.Draw(im)

    try:
        font_lg = ImageFont.truetype("msyh.ttc", 18)
        font_md = ImageFont.truetype("msyh.ttc", 12)
        font_xs = ImageFont.truetype("msyh.ttc", 11)
        font_sm = ImageFont.truetype("consola.ttf", 10)
    except OSError:
        font_lg = font_md = font_xs = font_sm = ImageFont.load_default()

    palette = {
        "old-library-hall": (106, 152, 198),
        "old-library-carrel": (78, 122, 174),
        "auditorium-hall": (198, 96, 86),
        "zijing-dorm-hall": (228, 206, 148),
        "zijing-washroom": (132, 212, 226),
        "dorm-counselor-101": (218, 148, 102),
        "dorm-grad-201": (166, 134, 206),
        "dorm-grad-202": (146, 114, 192),
        "dorm-grad-203": (184, 148, 216),
        "dorm-undergrad-301": (122, 186, 136),
        "dorm-undergrad-302": (98, 168, 120),
        "dorm-undergrad-303": (146, 204, 144),
        "shuimu-lotus-pond": (84, 174, 212),
        "great-lawn-plaza": (144, 196, 118),
        "second-gate-ginkgo": (224, 184, 96),
        "zijing-dining-hall": (236, 156, 98),
        "zijing-coffee-corner": (122, 178, 146),
        "xuetang-classroom": (196, 128, 118),
        "xuetang-seminar": (176, 108, 114),
        "zhaolan-hall": (196, 180, 146),
        "zhaolan-prof-1": (186, 136, 104),
        "zhaolan-prof-2": (166, 116, 94),
    }

    ox, oy = 0, 50
    n_spots = len(manifest["spots"])
    d.text(
        (14, 12),
        f"tsinghua-grid-v1 ({WIDTH_TILES}x{HEIGHT_TILES}) v3 破形拓扑图 · 8分区 / {len(ARENAS)}区域 / {n_spots}交互点 · {n_spots*(n_spots-1)}/{n_spots*(n_spots-1)} A* 全连通",
        fill=(248, 232, 164, 255),
        font=font_lg,
    )

    arena_grid = manifest["arena_grid"]
    collision = manifest["collision_grid"]
    water_mask = blueprint["water_mask"]
    doors_set = set(blueprint["doors"])

    for y in range(HEIGHT_TILES):
        for x in range(WIDTH_TILES):
            aid = arena_grid[y][x]
            x0, y0 = ox + x * cell, oy + y * cell
            if aid is None:
                col = (44, 50, 58)
            else:
                col = palette.get(aid, (140, 140, 140))
                if water_mask[y][x] and collision[y][x]:
                    col = (48, 124, 176)
                elif collision[y][x]:
                    col = tuple(max(20, c - 46) for c in col)
            d.rectangle([x0, y0, x0 + cell - 1, y0 + cell - 1], fill=col + (255,), outline=(30, 36, 42, 90))
            if (x, y) in doors_set:
                d.rectangle([x0 + 2, y0 + 2, x0 + cell - 3, y0 + cell - 3], fill=(255, 234, 122, 255), outline=(40, 30, 10, 255))

    axis_px = ox + int(CENTER_AXIS_X * cell)
    for y_dash in range(oy, oy + map_h, 16):
        d.line([(axis_px, y_dash), (axis_px, min(oy + map_h, y_dash + 9))], fill=(255, 92, 92, 220), width=2)
    d.rectangle([axis_px - 74, oy + 6, axis_px + 74, oy + 26], fill=(160, 28, 28, 220))
    d.text((axis_px - 68, oy + 8), "垂直中轴 x=42.0", fill=(255, 255, 255, 255), font=font_md)

    for lm in LANDMARK_SPECS:
        lx0 = ox + lm["tile_x"] * cell
        ly0 = oy + lm["tile_y"] * cell
        lx1 = lx0 + lm["width_tiles"] * cell
        ly1 = ly0 + lm["height_tiles"] * cell
        d.rectangle([lx0, ly0, lx1, ly1], outline=(255, 220, 80, 255), width=3)

    for idx, spot in enumerate(manifest["spots"], start=1):
        sx = ox + spot["tile"]["x"] * cell + cell // 2
        sy = oy + spot["tile"]["y"] * cell + cell // 2
        d.ellipse([sx - 8, sy - 8, sx + 8, sy + 8], fill=(20, 26, 32, 235), outline=(255, 236, 130, 255), width=2)
        d.text((sx - (6 if idx >= 10 else 3), sy - 5), str(idx), fill=(255, 255, 255, 255), font=font_sm)

    lx = map_w + 14
    ly = oy + 4
    d.text((lx, ly), "22 个区域 arena_id 图例（黄块=门洞，深色=2格墙/家具）", fill=(248, 232, 164, 255), font=font_md)
    ly += 22
    half_a = (len(ARENAS) + 1) // 2
    for i in range(half_a):
        a1 = ARENAS[i]
        c1 = palette[a1["arena_id"]]
        d.rectangle([lx, ly + 2, lx + 12, ly + 14], fill=c1 + (255,), outline=(220, 220, 220, 255))
        d.text((lx + 16, ly), f"{a1['name']} ({a1['arena_id']})", fill=(228, 236, 240, 255), font=font_xs)
        if i + half_a < len(ARENAS):
            a2 = ARENAS[i + half_a]
            c2 = palette[a2["arena_id"]]
            d.rectangle([lx + 280, ly + 2, lx + 292, ly + 14], fill=c2 + (255,), outline=(220, 220, 220, 255))
            d.text((lx + 296, ly), f"{a2['name']} ({a2['arena_id']})", fill=(228, 236, 240, 255), font=font_xs)
        ly += 19

    ly += 10
    d.text((lx, ly), f"照澜园↔紫荆学生宿舍直线距：{blueprint['zhaolan_to_dorm_tiles']} 格（>50格红线） · 全部建筑破形阶梯轮廓", fill=(136, 236, 178, 255), font=font_md)
    ly += 22
    d.text((lx, ly), f"{n_spots} 个全家具/景观点交互清单：", fill=(248, 232, 164, 255), font=font_md)
    ly += 20
    cols = 3
    per_col = math.ceil(n_spots / cols)
    col_w = 186
    for r in range(per_col):
        for c in range(cols):
            idx = c * per_col + r
            if idx < n_spots:
                sp = manifest["spots"][idx]
                d.text((lx + c * col_w, ly), f"{idx + 1:2d}.{sp['name']}", fill=(215, 226, 230, 255), font=font_xs)
        ly += 16

    out_path.parent.mkdir(parents=True, exist_ok=True)
    im.save(out_path)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--topology-out", type=Path, default=None)
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    manifest_path = repo_root / "backend" / "app" / "assets" / "maps" / MAP_ID / "manifest.json"
    tiled_path = repo_root / "frontend" / "public" / "maps" / MAP_ID / "tiled.json"
    tileset_path = repo_root / "frontend" / "public" / "maps" / MAP_ID / "tileset.png"

    manifest, tiled_map, blueprint = build_tsinghua_grid_v1()
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    tiled_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tiled_path.write_text(json.dumps(tiled_map, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    build_opensource_tileset_png(tileset_path)

    n_spots = len(manifest["spots"])
    n_slots = sum(len(s.get("slots", ())) for s in manifest["spots"])
    n_trees = len(blueprint["green_trees"]) + len(blueprint["pine_trees"]) + len(blueprint["ginkgo_trees"])
    print(
        f"Wrote {manifest_path} ({len(manifest['sectors'])} sectors, "
        f"{len(manifest['arenas'])} arenas, {n_spots} semantic spots, {n_slots} slots, {n_trees} safe trees, "
        f"zhaolan-to-dorm={blueprint['zhaolan_to_dorm_tiles']} tiles, "
        f"all {n_slots} slots connected via non-furniture aisles)"
    )

    if args.topology_out:
        render_arena_topology_png(manifest, blueprint, args.topology_out)
        print(f"Wrote topology preview {args.topology_out}")


if __name__ == "__main__":
    main()
