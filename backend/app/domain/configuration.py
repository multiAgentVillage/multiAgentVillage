"""Pure W2/v3 configuration validation and campus templates."""
from copy import deepcopy
import hashlib
from collections.abc import Callable
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, StrictBool, StrictInt, StrictStr, ValidationError

from app.domain.contract_types import ContractModel, Identifier, NonNegativeInt, PositiveInt
from app.domain.maps import MapNotFoundError, load_map_manifest


class ConfigurationError(ValueError):
    def __init__(self, message: str, path: tuple[str | int, ...] = (), *, detail: list[dict] | None = None):
        super().__init__(message)
        self.detail = detail or [{"loc": ["body", "config", *path], "msg": message, "type": "value_error"}]


BoundedId = Annotated[Identifier, Field(max_length=128)]
Name = Annotated[StrictStr, Field(min_length=1, max_length=200)]


class PositionConfig(ContractModel):
    x: Annotated[float, Field(strict=True, allow_inf_nan=False)]
    y: Annotated[float, Field(strict=True, allow_inf_nan=False)]


class LocationConfig(ContractModel):
    location_id: BoundedId
    name: Name
    position: PositionConfig
    capacity: NonNegativeInt | None


class RouteConfig(ContractModel):
    route_id: BoundedId
    from_location_id: BoundedId
    to_location_id: BoundedId
    path: Annotated[tuple[PositionConfig, ...], Field(min_length=2)]
    duration_ms: PositiveInt
    bidirectional: StrictBool


class ScheduleConfig(ContractModel):
    schedule_id: BoundedId | None = None
    at_sim_time_ms: NonNegativeInt
    target_location_id: BoundedId


class AgentConfig(ContractModel):
    agent_id: BoundedId
    name: Name
    biography: StrictStr
    interests: tuple[StrictStr, ...]
    goals: tuple[StrictStr, ...]
    initial_location_id: BoundedId
    schedule: tuple[ScheduleConfig, ...]


class ActivityConfig(ContractModel):
    activity_id: BoundedId
    name: Name
    location_id: BoundedId
    starts_at_ms: NonNegativeInt
    ends_at_ms: NonNegativeInt


class CampusConfig(ContractModel):
    schema_version: Literal[2]
    name: Name
    seed: StrictInt
    locations: Annotated[tuple[LocationConfig, ...], Field(min_length=5, max_length=5)]
    routes: tuple[RouteConfig, ...]
    agents: Annotated[tuple[AgentConfig, ...], Field(min_length=8, max_length=8)]
    activities: Annotated[tuple[ActivityConfig, ...], Field(min_length=1, max_length=1)]


class BudgetConfig(ContractModel):
    max_model_requests: Annotated[int, Field(strict=True, ge=0, le=100000)] = 2000
    max_input_tokens_per_call: PositiveInt = 3000
    max_output_tokens_per_call: PositiveInt = 400


class PerceptionConfig(ContractModel):
    vision_radius_tiles: PositiveInt = 6
    attention_bandwidth: PositiveInt = 6
    encounter_cooldown_ms: NonNegativeInt = 60000


class DialogueConfig(ContractModel):
    max_turns: PositiveInt = 4
    turn_duration_ms: PositiveInt = 4000
    max_message_chars: Annotated[int, Field(strict=True, ge=1, le=500)] = 160


class AgentV3Config(AgentConfig):
    tier: Literal["core", "background"] = "core"
    sprite_key: Annotated[StrictStr, Field(min_length=1, max_length=64)] = "default"
    initial_memories: Annotated[
        tuple[Annotated[StrictStr, Field(min_length=1, max_length=300)], ...],
        Field(max_length=20),
    ] = ()
    relationships: dict[BoundedId, Annotated[StrictStr, Field(min_length=1, max_length=200)]] = Field(
        default_factory=dict,
    )


class CampusV3Config(ContractModel):
    schema_version: Literal[3]
    name: Name
    seed: StrictInt
    map_id: BoundedId
    simulation_mode: Literal["rule", "hybrid"] = "rule"
    budget: BudgetConfig = Field(default_factory=BudgetConfig)
    perception: PerceptionConfig = Field(default_factory=PerceptionConfig)
    dialogue: DialogueConfig = Field(default_factory=DialogueConfig)
    locations: Annotated[tuple[LocationConfig, ...], Field(min_length=1, max_length=200)]
    routes: Annotated[tuple[RouteConfig, ...], Field(max_length=0)] = ()
    agents: Annotated[tuple[AgentV3Config, ...], Field(min_length=1, max_length=50)]
    activities: Annotated[tuple[ActivityConfig, ...], Field(min_length=0, max_length=20)] = ()


def _unique(items: list[dict], key: str, path: str) -> set[str]:
    identifiers = [item[key] for item in items]
    if len(set(identifiers)) != len(identifiers):
        raise ConfigurationError(f"{key}不能重复", (path,))
    return set(identifiers)


def _validate_v2(config: dict) -> dict:
    try:
        result = CampusConfig.model_validate(config).model_dump(mode="json")
    except ValidationError as error:
        detail = [{"loc": ["body", "config", *item["loc"]], "msg": item["msg"], "type": item["type"]}
                  for item in error.errors()]
        raise ConfigurationError("配置格式不正确", detail=detail) from error
    if not result["name"].strip():
        raise ConfigurationError("实验名称不能为空", ("name",))
    locations = _unique(result["locations"], "location_id", "locations")
    _unique(result["routes"], "route_id", "routes")
    _unique(result["agents"], "agent_id", "agents")
    _unique(result["activities"], "activity_id", "activities")
    positions = {item["location_id"]: item["position"] for item in result["locations"]}
    graph: dict[str, set[str]] = {identifier: set() for identifier in locations}
    for index, route in enumerate(result["routes"]):
        source, target = route["from_location_id"], route["to_location_id"]
        if source not in locations or target not in locations or source == target:
            raise ConfigurationError("路线端点必须引用两个不同的地点", ("routes", index))
        if route["path"][0] != positions[source] or route["path"][-1] != positions[target]:
            raise ConfigurationError("路线path的端点必须与地点坐标一致", ("routes", index, "path"))
        graph[source].add(target)
        if route["bidirectional"]:
            graph[target].add(source)
    for origin in locations:
        visited, remaining = set(), [origin]
        while remaining:
            node = remaining.pop()
            if node not in visited:
                visited.add(node)
                remaining.extend(graph[node] - visited)
        if visited != locations:
            raise ConfigurationError("地图必须连通，每个地点都应能到达其他地点", ("routes",))
    for index, agent in enumerate(result["agents"]):
        if agent["initial_location_id"] not in locations:
            raise ConfigurationError("角色起点不存在", ("agents", index, "initial_location_id"))
        schedule_ids = set()
        for number, item in enumerate(agent["schedule"]):
            if item["target_location_id"] not in locations:
                raise ConfigurationError("日程目标地点不存在", ("agents", index, "schedule", number, "target_location_id"))
            # Generated before storage; subsequent saves retain the identifier.
            item["schedule_id"] = item["schedule_id"] or f"schedule-{index + 1}-{number + 1}"
            if item["schedule_id"] in schedule_ids:
                raise ConfigurationError("角色的schedule_id不能重复", ("agents", index, "schedule", number, "schedule_id"))
            schedule_ids.add(item["schedule_id"])
        agent["schedule"].sort(key=lambda item: (item["at_sim_time_ms"], item["schedule_id"]))
    for index, activity in enumerate(result["activities"]):
        if activity["location_id"] not in locations:
            raise ConfigurationError("活动地点不存在", ("activities", index, "location_id"))
        if activity["ends_at_ms"] < activity["starts_at_ms"]:
            raise ConfigurationError("活动结束时间不能早于开始时间", ("activities", index, "ends_at_ms"))
    return result


def _validate_v3(config: dict) -> dict:
    try:
        result = CampusV3Config.model_validate(config).model_dump(mode="json")
    except ValidationError as error:
        detail = [{"loc": ["body", "config", *item["loc"]], "msg": item["msg"], "type": item["type"]}
                  for item in error.errors()]
        raise ConfigurationError("配置格式不正确", detail=detail) from error
    if not result["name"].strip():
        raise ConfigurationError("实验名称不能为空", ("name",))
    try:
        manifest = load_map_manifest(result["map_id"])
    except MapNotFoundError as error:
        raise ConfigurationError("指定的静态地图不存在", ("map_id",)) from error

    spots = manifest.spot_map()
    locations = _unique(result["locations"], "location_id", "locations")
    _unique(result["agents"], "agent_id", "agents")
    _unique(result["activities"], "activity_id", "activities")

    for index, location in enumerate(result["locations"]):
        spot = spots.get(location["location_id"])
        if spot is None:
            raise ConfigurationError("地点不在所选地图的spots中", ("locations", index, "location_id"))
        pos = location["position"]
        if abs(pos["x"] - spot.position.x) > 1e-6 or abs(pos["y"] - spot.position.y) > 1e-6:
            raise ConfigurationError("地点坐标必须与地图spot中心像素坐标一致", ("locations", index, "position"))
        location["position"] = {"x": spot.position.x, "y": spot.position.y}

    for index, agent in enumerate(result["agents"]):
        if agent["initial_location_id"] not in locations:
            raise ConfigurationError("角色起点不存在", ("agents", index, "initial_location_id"))
        for mem_idx, memory in enumerate(agent["initial_memories"]):
            if not memory.strip():
                raise ConfigurationError("初始记忆不能为空白文本", ("agents", index, "initial_memories", mem_idx))
        schedule_ids = set()
        for number, item in enumerate(agent["schedule"]):
            if item["target_location_id"] not in locations:
                raise ConfigurationError("日程目标地点不存在", ("agents", index, "schedule", number, "target_location_id"))
            item["schedule_id"] = item["schedule_id"] or f"schedule-{index + 1}-{number + 1}"
            if item["schedule_id"] in schedule_ids:
                raise ConfigurationError("角色的schedule_id不能重复", ("agents", index, "schedule", number, "schedule_id"))
            schedule_ids.add(item["schedule_id"])
        agent["schedule"].sort(key=lambda item: (item["at_sim_time_ms"], item["schedule_id"]))

    for index, activity in enumerate(result["activities"]):
        if activity["location_id"] not in locations:
            raise ConfigurationError("活动地点不存在", ("activities", index, "location_id"))
        if activity["ends_at_ms"] < activity["starts_at_ms"]:
            raise ConfigurationError("活动结束时间不能早于开始时间", ("activities", index, "ends_at_ms"))
    return result


def validate_config(config: dict) -> dict:
    """Return a detached JSON configuration, with stable ordered schedules."""
    if not isinstance(config, dict) or config.get("schema_version") not in (2, 3):
        raise ConfigurationError("旧版实验仅供查看，请从campus-w2或campus-v3模板新建", ("schema_version",))
    if config["schema_version"] == 2:
        return _validate_v2(config)
    return _validate_v3(config)


def normalize_config(name: str, config: dict) -> dict:
    if not isinstance(config, dict):
        raise ConfigurationError("config必须为JSON对象")
    normalized = deepcopy(config)
    normalized["name"] = name
    normalized = validate_config(normalized)
    if normalized["schema_version"] == 3:
        return normalized
    # Editing is deliberately limited to the fields exposed by the W2 form.
    # Compare by ID so array order is not mistaken for an editable map change.
    template = default_config()
    for field, identifier in (("locations", "location_id"), ("routes", "route_id"), ("activities", "activity_id")):
        expected = {item[identifier]: item for item in template[field]}
        actual = {item[identifier]: item for item in normalized[field]}
        if actual != expected:
            raise ConfigurationError("W2地点、路线及展示活动使用固定模板，不可编辑", (field,))
    return normalized


def preserve_schedule_ids(
    config: dict, previous_config: dict,
    *, new_id: Callable[[str, int], str] | None = None,
) -> dict:
    """Keep saved identities; a missing ID explicitly denotes a new schedule item.

    Run after structural validation, but pass the original submitted config so
    validation's temporary identifiers cannot masquerade as persisted identities.
    Whole-list replacement requires an explicit deletion save first, preventing a
    client from silently regenerating every identifier during a normal edit.
    """
    result = deepcopy(config)
    previous_agents = {agent["agent_id"]: agent for agent in previous_config["agents"]}
    for index, agent in enumerate(result["agents"]):
        previous = previous_agents.get(agent["agent_id"])
        if previous is None:
            raise ConfigurationError("编辑实验必须保留原有8名角色ID", ("agents", index, "agent_id"))
        original_ids = {item["schedule_id"] for item in previous["schedule"]}
        submitted_ids = {item.get("schedule_id") for item in agent["schedule"] if item.get("schedule_id") is not None}
        for number, item in enumerate(agent["schedule"]):
            identifier = item.get("schedule_id")
            if identifier is not None and identifier not in original_ids:
                raise ConfigurationError("日程标识必须沿用该角色已有ID；新增日程请留空ID",
                                         ("agents", index, "schedule", number, "schedule_id"))
        if original_ids and agent["schedule"] and not (original_ids & submitted_ids):
            raise ConfigurationError("不能在一次保存中替换全部日程标识；编辑请保留原ID，删除后可再新增",
                                     ("agents", index, "schedule"))
        for number, item in enumerate(agent["schedule"]):
            if item.get("schedule_id") is None:
                if new_id is None:
                    actor_hash = hashlib.sha256(agent["agent_id"].encode("utf-8")).hexdigest()[:16]
                    identifier = f"schedule-{actor_hash}-{number + 1}-{uuid4().hex[:16]}"
                else:
                    identifier = new_id(agent["agent_id"], number)
                if identifier in original_ids or identifier in submitted_ids:
                    raise ConfigurationError("新增日程标识冲突，请重试保存", ("agents", index, "schedule", number))
                item["schedule_id"] = identifier
                submitted_ids.add(identifier)
    return result


def preserve_v3_schedule_ids(
    config: dict, previous_config: dict,
    *, new_id: Callable[[str, int], str] | None = None,
) -> dict:
    """Preserve saved schedule IDs for retained v3 agents and mint IDs for new entries."""
    result = deepcopy(config)
    previous_agents = {agent["agent_id"]: agent for agent in previous_config["agents"]}
    for index, agent in enumerate(result["agents"]):
        previous = previous_agents.get(agent["agent_id"])
        original_ids = {item["schedule_id"] for item in previous["schedule"]} if previous else set()
        submitted_ids = {item.get("schedule_id") for item in agent["schedule"] if item.get("schedule_id") is not None}
        if previous is not None:
            for number, item in enumerate(agent["schedule"]):
                identifier = item.get("schedule_id")
                if identifier is not None and identifier not in original_ids:
                    raise ConfigurationError("日程标识必须沿用该角色已有ID；新增日程请留空ID",
                                             ("agents", index, "schedule", number, "schedule_id"))
            if original_ids and agent["schedule"] and not (original_ids & submitted_ids):
                raise ConfigurationError("不能在一次保存中替换全部日程标识；编辑请保留原ID，删除后可再新增",
                                         ("agents", index, "schedule"))
        for number, item in enumerate(agent["schedule"]):
            if item.get("schedule_id") is None or previous is None:
                if item.get("schedule_id") is not None and previous is None:
                    continue
                if new_id is None:
                    actor_hash = hashlib.sha256(agent["agent_id"].encode("utf-8")).hexdigest()[:16]
                    identifier = f"schedule-{actor_hash}-{number + 1}-{uuid4().hex[:16]}"
                else:
                    identifier = new_id(agent["agent_id"], number)
                if identifier in original_ids or identifier in submitted_ids:
                    raise ConfigurationError("新增日程标识冲突，请重试保存", ("agents", index, "schedule", number))
                item["schedule_id"] = identifier
                submitted_ids.add(identifier)
    return result


def default_config() -> dict:
    locations = [
        {"location_id": identifier, "name": name, "position": {"x": x, "y": y}, "capacity": None}
        for identifier, name, x, y in [
            ("dormitory", "宿舍", 100, 300), ("teaching-building", "教学楼", 100, 100),
            ("library", "图书馆", 350, 100), ("cafeteria", "食堂", 350, 300),
            ("activity-room", "活动室", 600, 100),
        ]
    ]
    positions = {item["location_id"]: item["position"] for item in locations}
    routes = []
    for identifier, source, target, duration in [
        ("dorm-teaching", "dormitory", "teaching-building", 8000),
        ("teaching-library", "teaching-building", "library", 8000),
        ("library-cafeteria", "library", "cafeteria", 8000),
        ("cafeteria-dorm", "cafeteria", "dormitory", 8000),
        ("teaching-activity", "teaching-building", "activity-room", 10000),
        ("activity-cafeteria", "activity-room", "cafeteria", 12000),
    ]:
        path = [positions[source], positions[target]]
        if identifier == "teaching-activity":
            path.insert(1, {"x": 350, "y": 60})
        routes.append({"route_id": identifier, "from_location_id": source, "to_location_id": target,
                       "path": path, "duration_ms": duration, "bidirectional": True})
    agents = []
    for identifier, name, source, schedule in [
        ("chen-yu", "陈宇", "teaching-building", [(5000, "activity-room")]),
        ("lin-xia", "林夏", "library", []), ("zhou-ning", "周宁", "activity-room", []),
        ("li-mu", "李沐", "cafeteria", [(10000, "library")]),
        ("wang-yue", "王悦", "dormitory", [(0, "cafeteria")]),
        ("zhao-hang", "赵航", "teaching-building", [(20000, "library")]),
        ("sun-ke", "孙可", "library", []),
        ("xu-an", "许安", "activity-room", [(15000, "dormitory")]),
    ]:
        agents.append({"agent_id": identifier, "name": name, "biography": f"校园成员{name}",
                       "interests": ["阅读", "校园活动"], "goals": ["按日程完成校园活动"],
                       "initial_location_id": source,
                       "schedule": [{"schedule_id": f"{identifier}-{index + 1}", "at_sim_time_ms": time,
                                     "target_location_id": target} for index, (time, target) in enumerate(schedule)]})
    return validate_config({"schema_version": 2, "name": "W2校园规则演示", "seed": 7,
                            "locations": locations, "routes": routes, "agents": agents,
                            "activities": [{"activity_id": "reading-club", "name": "社团读书会",
                                            "location_id": "activity-room", "starts_at_ms": 60000,
                                            "ends_at_ms": 120000}]})


def _build_town25_config(manifest, locations: list[dict]) -> dict:
    """25-agent tiered preset (8 core + 17 background) spanning all 26 spots across 0–900s."""
    core_specs = [
        (
            "chen-yu", "陈宇", "library-desk-1", "student-1",
            "热爱组织校园读书会的中文系大三学生，为人热心且细心，擅长协调场地与通知同伴。",
            ["读书会", "文学交流", "校园活动组织"],
            ["把读书会改到静谧研习隔间（library-carrel）的消息告诉打算去活动室的同学，并前往汇合"],
            [
                "刚收到社团通知：今天社团读书会因活动室维修，临时改到图书馆静谧研习隔间（library-carrel）举行，需尽快告诉林夏与周宁。",
                "林夏就在旁边的图书馆中央书桌，可以先和她打招呼说明改址情况。",
            ],
            {"林夏": "读书会搭档，常一起讨论书单", "周宁": "活动中心干事", "孙可": "在静谧研习隔间常碰面的学长"},
            [(75000, "library-carrel")],
        ),
        (
            "lin-xia", "林夏", "library-desk-2", "student-2",
            "喜欢科幻文学与咖啡的计算机系女生，做事有条理，得知日程变动后会果断调整路线。",
            ["科幻文学", "手冲咖啡", "社团读书会"],
            ["按时参加今天的社团读书会，若听说改址就立刻前往新地点，会后再去咖啡角小憩"],
            [
                "我原计划稍后去活动室社团圆桌（activity-table）参加社团读书会，听说大家原本约在那里。",
            ],
            {"陈宇": "读书会联络人，消息可靠", "苏晴": "同系学姐，常聊技术沙龙", "顾泽": "校刊熟人"},
            [(20000, "activity-table")],
        ),
        (
            "zhou-ning", "周宁", "activity-table", "student-3",
            "认真负责的学生活动中心干事，统筹社团物资与校园场地公告，熟悉各个社团的安排。",
            ["社团统筹", "海报设计", "阅读"],
            ["整理活动室社团物资，确认读书会与研讨室沙龙的场地沟通顺畅"],
            [
                "活动室社团圆桌（activity-table）等会儿要检修电路，需要把读书会改址到 library-carrel 的提醒留给路过同学。",
                "今天下午研讨室圆桌（seminar-table）还有一场算法与设计沙龙，苏晴正在负责筹备。",
            ],
            {"陈宇": "读书会组织搭档", "苏晴": "研讨室沙龙主讲人"},
            [(120000, "seminar-table")],
        ),
        (
            "li-mu", "李沐", "cafeteria-table-1", "student-4",
            "外向好奇的校园新媒体记者，喜欢在食堂、广场和咖啡角与同学聊天采风。",
            ["校园新闻", "摄影", "人物采访"],
            ["在食堂吃过简餐后去发现校园里有趣的活动并采集图文素材，顺便与顾泽对接校刊专栏"],
            [
                "今天要写一篇校园活动观察报道，听说中心广场和图书馆今天都有热闹的社团活动。",
            ],
            {"王悦": "摄影社好友，经常搭档采风", "顾泽": "校刊编辑，约好了交稿"},
            [(40000, "plaza-bulletin")],
        ),
        (
            "wang-yue", "王悦", "cafeteria-counter", "student-5",
            "开朗热情的校园摄影社成员，喜欢拉着好友一起去广场与花园拍光影素材。",
            ["校园摄影", "美食探索", "户外打卡"],
            ["把中心广场喷泉长椅（plaza-fountain）的摄影社打卡活动告诉李沐，并约他一起过去拍素材"],
            [
                "摄影社刚在中心广场喷泉长椅（plaza-fountain）搭好打卡展板，我想叫上食堂里的李沐一起去拍照。",
            ],
            {"李沐": "校园记者好友，常一起跑现场"},
            [(50000, "plaza-fountain")],
        ),
        (
            "su-qing", "苏晴", "seminar-table", "student-6",
            "思维敏捷的计算机系研二学生，正在研讨室筹备算法与交互设计沙龙。",
            ["算法设计", "交互系统", "学术沙龙"],
            ["在研讨室圆桌（seminar-table）布置沙龙资料，并去咖啡角找校刊编辑顾泽确认活动宣传稿"],
            [
                "算法与设计沙龙将在研讨室圆桌（seminar-table）举行，我需要提前把提纲同步给咖啡角窗边座（cafe-window）的顾泽。",
            ],
            {"顾泽": "负责沙龙报道的校刊编辑", "林夏": "计算机系学妹", "周宁": "活动中心协调人"},
            [(55000, "cafe-window")],
        ),
        (
            "sun-ke", "孙可", "library-carrel", "student-7",
            "安静专注的研一学生，习惯在静谧研习隔间写读书笔记，也乐于接待来访的读书会同学。",
            ["学术阅读", "文献笔记", "静谧自习"],
            ["在静谧研习隔间整理读书会参考书单，接待陆续到来的同学并交流心得"],
            [
                "图书馆静谧研习隔间（library-carrel）很安静，我已经提前占好位置迎接读书会同学。",
            ],
            {"陈宇": "经常借书交流的学弟", "林夏": "读书会成员"},
            [(240000, "seminar-table")],
        ),
        (
            "gu-ze", "顾泽", "cafe-window", "student-8",
            "温和健谈的校刊编辑，常驻咖啡角窗边座约稿策划，正在组织下午的校园分享会。",
            ["校刊编辑", "手冲咖啡", "专题策划"],
            ["在咖啡角筹备午后分享会（cafe-chat），并向苏晴和李沐收集沙龙与摄影打卡的一手素材"],
            [
                "咖啡角窗边座（cafe-window）下午有校园分享会，我在等苏晴或李沐带回沙龙与广场打卡的稿件素材。",
            ],
            {"苏晴": "算法沙龙主讲人", "李沐": "校报搭档记者"},
            [(105000, "plaza-fountain")],
        ),
    ]

    # 17 background agents distributed across the remaining 18 spots, with staggered 0–900s routes
    # covering all 26 spots continuously across a 10–15 minute soak run.
    all_spot_ids = [
        "lecture-podium", "lecture-seats-front", "lecture-seats-back", "seminar-table", "seminar-whiteboard",
        "library-desk-1", "library-desk-2", "library-stacks", "library-carrel",
        "activity-stage", "activity-table", "activity-corner",
        "dorm-lounge", "dorm-noticeboard", "dorm-room-a", "dorm-room-b", "dorm-room-c",
        "cafeteria-counter", "cafeteria-table-1", "cafeteria-table-2", "cafe-bar", "cafe-window",
        "plaza-fountain", "plaza-bulletin", "garden-bench", "garden-pavilion",
    ]
    bg_specs = [
        ("zhao-hang", "赵航", "lecture-seats-front", "student-9", "自动化专业学生，按课表往返阶梯教室、图书馆与食堂。", ["实验报告", "专业文献"]),
        ("xu-an", "许安", "dorm-lounge", "student-10", "随和低调的宿舍楼同学，规律作息往返宿舍、食堂与花园。", ["音乐", "食堂美食"]),
        ("he-ran", "何然", "lecture-podium", "student-11", "教学楼助教，定时在教室、研讨室和图书馆巡查资料。", ["助教答疑", "课程讲义"]),
        ("shen-yi", "沈一", "lecture-seats-back", "student-12", "电子工程系本科生，喜欢在后排自习后去广场散步。", ["电路设计", "校园漫步"]),
        ("song-qi", "宋琪", "seminar-whiteboard", "student-13", "工业设计系学生，经常在白板区画草图再去咖啡角买饮品。", ["草图绘制", "工业设计"]),
        ("tang-mo", "唐墨", "library-stacks", "student-14", "历史系学生，热爱翻阅期刊书架并到湖畔凉亭读书。", ["近代史", "期刊阅读"]),
        ("lu-yao", "陆遥", "activity-stage", "student-15", "话剧社成员，在活动室展示区排练并四处贴社团通知。", ["舞台排练", "话剧表演"]),
        ("fang-zhou", "方舟", "activity-corner", "student-16", "棋牌社爱好者，常在活动室茶水角和广场长椅放松。", ["围棋", "茶水闲聊"]),
        ("gao-yuan", "高远", "dorm-noticeboard", "student-17", "宿舍楼层长，经常查看宿舍与广场公告牌同步日常信息。", ["志愿服务", "通知传达"]),
        ("bai-lu", "白露", "dorm-room-a", "student-18", "外语学院学生，规律晨读后前往教学楼与图书馆复习。", ["英语口语", "笔记整理"]),
        ("cheng-xi", "程曦", "dorm-room-b", "student-19", "数学系学生，习惯在宿舍书桌刷题后再到研习间讨论。", ["数理推导", "安静自习"]),
        ("du-fan", "杜帆", "dorm-room-c", "student-20", "体育社团成员，常在花园草坪、广场和食堂之间活动。", ["慢跑", "户外运动"]),
        ("ye-qing", "叶清", "cafeteria-table-2", "student-21", "食品科学专业学生，喜欢品鉴食堂餐点与咖啡角新品。", ["营养搭配", "美食品鉴"]),
        ("han-xue", "韩雪", "cafe-bar", "student-22", "音乐社成员，常在咖啡吧台买拿铁后去活动室练琴。", ["吉他弹唱", "咖啡文化"]),
        ("qian-sen", "钱森", "plaza-fountain", "student-23", "建筑系学生，喜欢在广场和凉亭观察校园空间与人流。", ["校园写生", "空间观察"]),
        ("wei-lan", "魏岚", "plaza-bulletin", "student-24", "信息管理系学生，习惯查看公告牌并按计划打卡各功能区。", ["信息检索", "校园探索"]),
        ("xu-chen", "徐晨", "garden-bench", "student-25", "生物系学生，常在南侧草坪花园与湖畔凉亭观察植物。", ["植物图鉴", "自然笔记"]),
    ]

    agents: list[dict] = []
    for (
        identifier, name, source, sprite_key, biography, interests, goals,
        initial_memories, relationships, schedule,
    ) in core_specs:
        agents.append({
            "agent_id": identifier,
            "name": name,
            "biography": biography,
            "interests": interests,
            "goals": goals,
            "initial_location_id": source,
            "tier": "core",
            "sprite_key": sprite_key,
            "initial_memories": initial_memories,
            "relationships": relationships,
            "schedule": [
                {
                    "schedule_id": f"{identifier}-{index + 1}",
                    "at_sim_time_ms": at_ms,
                    "target_location_id": target,
                }
                for index, (at_ms, target) in enumerate(schedule)
            ],
        })

    for idx, (identifier, name, source, sprite_key, biography, interests) in enumerate(bg_specs):
        # 10 staggered hops spanning ~15s..885s so background traffic stays smooth for 15 minutes
        # and every single spot (including garden-pavilion) is visited early and repeatedly.
        hops: list[dict] = []
        prev_loc = source
        start_offset = 15000 + (idx % 9) * 5000
        for step in range(10):
            at_ms = min(885000, start_offset + step * 90000)
            if idx == len(bg_specs) - 1 and step == 0:
                target = "garden-pavilion"
            else:
                spot_idx = (idx * 3 + step * 5 + 1) % len(all_spot_ids)
                target = all_spot_ids[spot_idx]
                if target == prev_loc:
                    target = all_spot_ids[(spot_idx + 1) % len(all_spot_ids)]
            prev_loc = target
            hops.append({
                "schedule_id": f"{identifier}-{step + 1}",
                "at_sim_time_ms": at_ms,
                "target_location_id": target,
            })
        agents.append({
            "agent_id": identifier,
            "name": name,
            "biography": biography,
            "interests": interests,
            "goals": ["按校园日常日程有序移动与学习"],
            "initial_location_id": source,
            "tier": "background",
            "sprite_key": sprite_key,
            "initial_memories": [],
            "relationships": {},
            "schedule": hops,
        })

    return validate_config({
        "schema_version": 3,
        "name": "25人校园小镇（分层混合模式）",
        "seed": 7,
        "map_id": manifest.map_id,
        "simulation_mode": "hybrid",
        "budget": {
            "max_model_requests": 1200,
            "max_input_tokens_per_call": 3000,
            "max_output_tokens_per_call": 450,
        },
        "perception": {
            "vision_radius_tiles": 6,
            "attention_bandwidth": 6,
            "encounter_cooldown_ms": 60000,
        },
        "dialogue": {
            "max_turns": 4,
            "turn_duration_ms": 4000,
            "max_message_chars": 160,
        },
        "locations": locations,
        "routes": [],
        "agents": agents,
        "activities": [
            {
                "activity_id": "reading-club",
                "name": "社团读书会",
                "location_id": "library-carrel",
                "starts_at_ms": 30000,
                "ends_at_ms": 900000,
            },
            {
                "activity_id": "photo-walk",
                "name": "摄影社广场打卡",
                "location_id": "plaza-fountain",
                "starts_at_ms": 20000,
                "ends_at_ms": 900000,
            },
            {
                "activity_id": "tech-salon",
                "name": "算法与设计沙龙",
                "location_id": "seminar-table",
                "starts_at_ms": 120000,
                "ends_at_ms": 840000,
            },
            {
                "activity_id": "cafe-chat",
                "name": "咖啡角午后分享会",
                "location_id": "cafe-window",
                "starts_at_ms": 240000,
                "ends_at_ms": 900000,
            },
        ],
    })


V3PresetName = Literal["demo8", "demo8_hybrid", "town25", "tsinghua17", "tsinghua17_hybrid"]


def _build_tsinghua17_config(
    manifest,
    locations: list[dict],
    *,
    simulation_mode: Literal["rule", "hybrid"],
) -> dict:
    """17 all-core agents on tsinghua-grid-v1 (2 profs + 1 counselor + 3 grads + 11 undergrads)."""
    specs = [
        (
            "shen-zhixing", "沈知行", "zhaolan-prof-1-study", "student-1",
            "清华建筑与人文学院教授，居住在照澜园西苑，长期研究清华大学早期建筑与园林美学，温和博学且乐于启发后辈。",
            ["建筑史", "清华园林", "古典文献", "跨学科对话"],
            ["前往清华学堂与大礼堂准备跨学科讲座，并与陆明远教授及建筑系学生交流二校门与老馆空间历史"],
            [
                "今天大礼堂演讲台（auditorium-stage）有前沿跨学科讲座，我准备以清华老馆与二校门空间格局为例作开场发言。",
                "住在照澜园东苑的陆明远教授也受邀在清华学堂研讨圆桌（xuetang-seminar-table）主持 AI 与人文研讨。",
            ],
            {"陆明远": "照澜园近邻与跨学科合作教授", "孙可": "建筑系博士生", "林夏": "常来请教古典文献的人文系硕士生"},
            [(25000, "xuetang-podium"), (85000, "auditorium-stage"), (220000, "old-lib-reading-corner")],
        ),
        (
            "lu-mingyuan", "陆明远", "zhaolan-prof-2-study", "student-2",
            "清华计算机与人工智能系教授，居住在照澜园东苑，思维敏锐务实，关注多智能体系统与人机协作。",
            ["人工智能", "多智能体系统", "学术研讨", "手冲咖啡"],
            ["主持清华学堂 AI 与人文研讨会，并与博士生陈宇及沈知行教授探讨多智能体仿真实验"],
            [
                "今天清华学堂研讨圆桌（xuetang-seminar-table）有一场 AI 与人文研讨会，我需要和博士生陈宇确认演示提纲。",
                "沈知行教授刚才提到大礼堂有前沿讲座，结束后可以约他在紫荆咖啡角聊合作课题。",
            ],
            {"沈知行": "照澜园近邻与跨学科合作教授", "陈宇": "计算机系直博生", "苏晴": "计算机系优秀本科生"},
            [(30000, "xuetang-seminar-table"), (120000, "auditorium-stage"), (250000, "canteen-coffee-lounge")],
        ),
        (
            "zhou-ning", "周宁", "dorm-counselor-101-office", "student-3",
            "紫荆学生宿舍楼驻楼辅导员，居住在一楼 101 办公室单间，细心亲和，熟悉楼里每位本科生和研博生的近况。",
            ["学生联络", "活动统筹", "心理谈心", "校园公益"],
            ["在宿舍公告栏更新本周大礼堂讲座与荷塘诗会通知，并巡查紫荆楼与大草坪关心同学们的状态"],
            [
                "刚收到校团委通知：今天大礼堂有跨学科讲座，荷塘八角亭（lotus-pavilion）还有秋日诗会与写生，需要在宿舍公告栏同步给同学们。",
                "303 宿舍留出了一张空床位，之后可能会迎来新加入的同学。",
            ],
            {"陈宇": "热心帮忙的研博骨干", "李沐": "301 宿舍活跃的新闻记者", "苏晴": "302 宿舍学委"},
            [(15000, "dorm-bulletin"), (70000, "great-lawn-center"), (170000, "canteen-dining-tables")],
        ),
        (
            "chen-yu", "陈宇", "dorm-grad-201-study", "student-4",
            "计算机系博士生，住在紫荆楼研博 201 单间，做事条理清晰，协助陆明远教授组织算法与人文研讨会。",
            ["多智能体研究", "开源工具", "学术分享", "读书会"],
            ["先去老馆研习间整理研讨提纲，再前往清华学堂研讨圆桌与陆明远教授和同学们对接"],
            [
                "陆明远教授约我在清华学堂研讨圆桌（xuetang-seminar-table）碰头准备 AI 与人文研讨会。",
                "老馆研习间（old-lib-carrel-desks）很适合静心核对实验数据。",
            ],
            {"陆明远": "博士导师", "林夏": "同楼研博好友", "苏晴": "常请教科研问题的本科生"},
            [(20000, "old-lib-carrel-desks"), (110000, "xuetang-seminar-table"), (240000, "canteen-coffee-bar")],
        ),
        (
            "lin-xia", "林夏", "dorm-grad-202-desk", "student-5",
            "人文学院硕士生，住在紫荆楼研博 202 单间，热爱现当代文学与水木荷塘风景，是荷塘秋日诗会的发起人之一。",
            ["现当代文学", "诗歌朗诵", "荷塘漫步", "手冲咖啡"],
            ["去老馆查阅诗会参考集，并在荷塘八角亭主持秋日诗会与写生交流"],
            [
                "今天荷塘八角亭（lotus-pavilion）有秋日诗会与写生，我打算邀请喜欢摄影的李沐和画画的王悦一起来记录。",
                "老馆二层阅览桌窗边视野极佳，可以先去整理朗诵选段。",
            ],
            {"沈知行": "常请教的人文系教授", "陈宇": "同楼研博好友", "王悦": "一起策划诗会写生的本科生"},
            [(25000, "old-lib-desks"), (90000, "lotus-pavilion"), (230000, "canteen-coffee-lounge")],
        ),
        (
            "sun-ke", "孙可", "dorm-grad-203-study", "student-6",
            "建筑学院博士生，住在紫荆楼研博 203 单间，沉稳专注，随身携带速写本测绘二校门与大礼堂尺度。",
            ["历史建筑测绘", "校园速写", "文献检索", "园林摄影"],
            ["先到老馆藏书架借阅建筑图录，再去二校门与大礼堂现场观察秋日斜阳下的空间尺度"],
            [
                "沈知行教授今天在大礼堂演讲台讲清华老建筑史，我想提前去二校门牌坊（second-gate-arch）画一张实景速写带过去。",
            ],
            {"沈知行": "博士导师", "宋琪": "对工业与建筑设计都感兴趣的本科生"},
            [(20000, "old-lib-stacks"), (95000, "second-gate-arch"), (190000, "auditorium-seats")],
        ),
        (
            "li-mu", "李沐", "dorm-301-beds", "student-7",
            "301 宿舍本科生，校园新媒体与校报活跃记者，好奇心强，喜欢拿着相机穿梭在紫荆食堂、大草坪和荷塘之间采风。",
            ["校园新闻", "纪实摄影", "人物专访", "美食打卡"],
            ["先去紫荆食堂吃早午餐并和大草坪公告牌前的同学聊新闻线索，再去荷塘和大礼堂拍摄活动素材"],
            [
                "今天要写一篇清华秋日校园生活纪实，大草坪公告牌、荷塘八角亭诗会和大礼堂讲座都是绝佳选题。",
            ],
            {"王悦": "301 同寝室兼摄影搭档", "周宁": "紫荆宿舍辅导员", "顾泽": "校刊文字搭档"},
            [(15000, "canteen-dining-tables"), (65000, "plaza-notice-board"), (145000, "lotus-pavilion")],
        ),
        (
            "wang-yue", "王悦", "dorm-301-beds", "student-8",
            "301 宿舍本科生，美术与视觉设计爱好者，性格开朗，喜欢边喝拿铁边在水木荷塘与银杏大道写生。",
            ["水彩写生", "海报视觉", "咖啡文化", "校园漫步"],
            ["去紫荆咖啡吧台买一杯热拿铁，然后前往荷塘八角亭参加秋日诗会与写生"],
            [
                "荷塘月色今天水波清亮、银杏初黄，林夏学姐约大家在荷塘八角亭（lotus-pavilion）一起写生。",
            ],
            {"李沐": "301 室友与采风搭档", "林夏": "荷塘诗会组织者"},
            [(20000, "canteen-coffee-bar"), (85000, "lotus-pavilion"), (210000, "ginkgo-promenade")],
        ),
        (
            "zhao-hang", "赵航", "dorm-301-beds", "student-9",
            "301 宿舍本科生，自动化系大三学生，作息规律踏实，课余热衷机器人控制和图书馆刷题。",
            ["控制理论", "嵌入式硬件", "图书馆自习", "长跑"],
            ["前往清华学堂听课自习，随后到老馆阅览桌整理实验报告"],
            [
                "上午在清华学堂课桌区（xuetang-desks）有专业课，下课后打算去老馆阅览桌完成控制实验代码。",
            ],
            {"何然": "经常一起刷题的 302 同学", "许安": "301 室友"},
            [(18000, "xuetang-desks"), (105000, "old-lib-desks"), (200000, "canteen-counter")],
        ),
        (
            "xu-an", "许安", "dorm-301-beds", "student-10",
            "301 宿舍本科生，吉他与校园民谣社成员，性格随和幽默，常在宿舍起居厅和大草坪弹唱放松。",
            ["民谣吉他", "音频制作", "大草坪晒太阳", "社团演出"],
            ["先在宿舍起居厅练一会儿和弦，再去大礼堂和荷塘湖畔找灵感"],
            [
                "听说大礼堂今天有讲座，荷塘八角亭有诗会，想去听听大家的故事顺便构思新歌旋律。",
            ],
            {"赵航": "301 室友", "白露": "同样活跃于文艺社团的 303 同学"},
            [(22000, "dorm-lobby-lounge"), (75000, "auditorium-seats"), (180000, "lotus-shore-bench")],
        ),
        (
            "su-qing", "苏晴", "dorm-302-beds", "student-11",
            "302 宿舍本科生，计算机系学委，逻辑严密又热心助人，正准备加入陆明远教授的本科生科研计划。",
            ["算法竞赛", "系统架构", "学术研讨", "咖啡社交"],
            ["先去清华学堂上专业课，再到研讨圆桌旁听陆明远教授和陈宇学长的 AI 研讨会"],
            [
                "我很想加入陆明远教授课题组，今天在清华学堂研讨圆桌（xuetang-seminar-table）可以当面向教授和陈宇学长请教。",
            ],
            {"陆明远": "心仪的本科生科研导师", "陈宇": "计算机系博士生学长", "顾泽": "302 室友"},
            [(16000, "xuetang-desks"), (115000, "xuetang-seminar-table"), (235000, "canteen-coffee-lounge")],
        ),
        (
            "gu-ze", "顾泽", "dorm-302-beds", "student-12",
            "302 宿舍本科生，中文系大二学生兼校刊副主编，语气温和健谈，喜欢在咖啡角沙发和老馆阅读角构思特稿。",
            ["校刊编辑", "人文随笔", "咖啡茶话", "古典文学"],
            ["去紫荆咖啡角沙发座约稿整理选题，再到老馆阅读沙发角与同学交流书单"],
            [
                "紫荆咖啡角午后有学术茶话会（canteen-coffee-lounge），我想顺便向李沐收集今天的校园纪实照片。",
            ],
            {"李沐": "校报摄影记者", "苏晴": "302 室友", "唐墨": "常讨论历史书单的 303 同学"},
            [(24000, "canteen-coffee-lounge"), (95000, "old-lib-reading-corner"), (215000, "auditorium-hearth")],
        ),
        (
            "he-ran", "何然", "dorm-302-beds", "student-13",
            "302 宿舍本科生，物理系学生，专注严谨，习惯在老馆静谧研习间推导公式并偶尔去大草坪散步放空。",
            ["理论物理", "数学推导", "安静自习", "观星"],
            ["前往清华学堂听课后，转场老馆研习间完成本周量子力学作业"],
            [
                "老馆静谧研习间（old-lib-carrel-desks）灯光柔和安静，最适合连续推导物理习题。",
            ],
            {"赵航": "常一起讨论数理问题的同学", "沈一": "302 室友"},
            [(20000, "xuetang-desks"), (100000, "old-lib-carrel-desks"), (225000, "plaza-benches")],
        ),
        (
            "shen-yi", "沈一", "dorm-302-beds", "student-14",
            "302 宿舍本科生，电子工程系大二学生，充满活力，喜欢先在紫荆食堂补充能量再去大草坪和学堂活动。",
            ["芯片设计", "电子DIY", "食堂探索", "户外散步"],
            ["先去紫荆食堂打餐台品尝今日特色窗口，再去大草坪与同学们汇合参加校园活动"],
            [
                "紫荆食堂今天有现炒浇头和热豆浆，吃完打算去大草坪中央广场看看社团展位。",
            ],
            {"何然": "302 室友", "宋琪": "一起做硬件外壳设计的同学"},
            [(14000, "canteen-counter"), (70000, "great-lawn-center"), (165000, "xuetang-desks")],
        ),
        (
            "song-qi", "宋琪", "dorm-303-beds", "student-15",
            "303 宿舍本科生，工业与交互设计专业，审美敏锐，喜欢观察校园里的光影、建筑曲线与人们的动线。",
            ["交互设计", "产品草图", "荷塘摄影", "咖啡社交"],
            ["去紫荆食堂吃简餐后，漫步荷塘石桥与瀑布观景台寻找设计灵感"],
            [
                "荷塘石桥（lotus-stone-bridge）与西北瀑布观景台的水景层次感很适合做交互界面配色参考。",
            ],
            {"孙可": "经常交流建筑美学的博士生", "唐墨": "303 室友", "白露": "303 室友"},
            [(18000, "canteen-dining-tables"), (80000, "lotus-stone-bridge"), (195000, "lotus-waterfall-view")],
        ),
        (
            "tang-mo", "唐墨", "dorm-303-beds", "student-16",
            "303 宿舍本科生，历史系大三学生，博闻强记，热爱研究清华校史、二校门旧闻与老馆善本。",
            ["校史研究", "近现代史", "旧书收藏", "银杏漫步"],
            ["先去老馆藏书架检索校史档案，再走过二校门牌坊去大礼堂听沈知行教授的讲座"],
            [
                "沈知行教授今天在大礼堂讲清华早期建筑史，我想提前去老馆藏书架（old-lib-stacks）翻翻旧校志。",
            ],
            {"沈知行": "十分敬仰的历史建筑学者", "顾泽": "校刊历史专栏约稿人", "宋琪": "303 室友"},
            [(22000, "old-lib-stacks"), (90000, "second-gate-arch"), (160000, "auditorium-seats")],
        ),
        (
            "bai-lu", "白露", "dorm-303-beds", "student-17",
            "303 宿舍本科生，外语与话剧社成员，表达流利富有感染力，喜欢在大礼堂观演并在银杏大道朗读。",
            ["舞台表演", "双语主持", "银杏散步", "人文讲座"],
            ["先前往大礼堂听跨学科讲座并感受舞台声场，午后沿银杏林荫大道散步去咖啡角聊天"],
            [
                "大礼堂红砖穹顶下的讲座氛围一直很迷人，听完讲座可以去银杏大道和荷塘边排练台词。",
            ],
            {"许安": "文艺社团好友", "宋琪": "303 室友", "唐墨": "303 室友"},
            [(26000, "auditorium-seats"), (125000, "ginkgo-promenade"), (240000, "canteen-coffee-lounge")],
        ),
    ]

    agents: list[dict] = []
    for (
        identifier, name, source, sprite_key, biography, interests, goals,
        initial_memories, relationships, schedule,
    ) in specs:
        agents.append({
            "agent_id": identifier,
            "name": name,
            "biography": biography,
            "interests": interests,
            "goals": goals,
            "initial_location_id": source,
            "tier": "core",
            "sprite_key": sprite_key,
            "initial_memories": initial_memories if simulation_mode == "hybrid" else [],
            "relationships": relationships if simulation_mode == "hybrid" else {},
            "schedule": [
                {
                    "schedule_id": f"{identifier}-{index + 1}",
                    "at_sim_time_ms": at_ms,
                    "target_location_id": target,
                }
                for index, (at_ms, target) in enumerate(schedule)
            ],
        })

    is_hybrid = simulation_mode == "hybrid"
    return validate_config({
        "schema_version": 3,
        "name": "清华园 17 人全核心（混合模型）" if is_hybrid else "清华园 17 人全核心（纯规则）",
        "seed": 7,
        "map_id": manifest.map_id,
        "simulation_mode": simulation_mode,
        "budget": {
            "max_model_requests": 1200 if is_hybrid else 0,
            "max_input_tokens_per_call": 8000,
            "max_output_tokens_per_call": 450 if is_hybrid else 400,
        },
        "perception": {
            "vision_radius_tiles": 6,
            "attention_bandwidth": 6,
            "encounter_cooldown_ms": 50000 if is_hybrid else 60000,
        },
        "dialogue": {
            "max_turns": 4,
            "turn_duration_ms": 4000,
            "max_message_chars": 160,
        },
        "locations": locations,
        "routes": [],
        "agents": agents,
        "activities": [
            {
                "activity_id": "tsinghua-lecture",
                "name": "大礼堂前沿跨学科讲座",
                "location_id": "auditorium-stage",
                "starts_at_ms": 60000,
                "ends_at_ms": 360000,
            },
            {
                "activity_id": "lotus-poetry-salon",
                "name": "荷塘月色秋日诗会与写生",
                "location_id": "lotus-pavilion",
                "starts_at_ms": 90000,
                "ends_at_ms": 420000,
            },
            {
                "activity_id": "xuetang-ai-seminar",
                "name": "清华学堂 AI 与人文研讨会",
                "location_id": "xuetang-seminar-table",
                "starts_at_ms": 150000,
                "ends_at_ms": 480000,
            },
            {
                "activity_id": "zijing-coffee-chat",
                "name": "紫荆咖啡角学术茶话会",
                "location_id": "canteen-coffee-lounge",
                "starts_at_ms": 240000,
                "ends_at_ms": 540000,
            },
        ],
    })


def default_v3_config(preset: V3PresetName = "demo8") -> dict:
    if preset not in ("demo8", "demo8_hybrid", "town25", "tsinghua17", "tsinghua17_hybrid"):
        raise ConfigurationError(f"当前阶段暂不支持预设 {preset}", ("preset",))
    map_id = "tsinghua-grid-v1" if preset in ("tsinghua17", "tsinghua17_hybrid") else "campus-grid-v1"
    manifest = load_map_manifest(map_id)
    locations = [
        {
            "location_id": spot.location_id,
            "name": spot.name,
            "position": {"x": spot.position.x, "y": spot.position.y},
            "capacity": spot.capacity,
        }
        for spot in manifest.spots
    ]
    if preset == "tsinghua17_hybrid":
        return _build_tsinghua17_config(manifest, locations, simulation_mode="hybrid")
    if preset == "tsinghua17":
        return _build_tsinghua17_config(manifest, locations, simulation_mode="rule")
    if preset == "town25":
        return _build_town25_config(manifest, locations)
    if preset == "demo8_hybrid":
        hybrid_specs = [
            (
                "chen-yu", "陈宇", "library-desk-1", "student-1", "core",
                "热爱组织校园读书会的中文系大三学生，为人热心且细心，擅长协调场地与通知同伴。",
                ["读书会", "文学交流", "校园活动组织"],
                ["尽快把读书会临时改到图书馆静谧研习隔间（library-carrel）的消息告诉打算去活动室的同学，并前往静谧研习隔间汇合"],
                [
                    "刚收到社团通知：今天社团读书会因为活动室维修，临时改到图书馆静谧研习隔间（library-carrel）举行，需要尽快告诉正准备去活动室的林夏等同学。",
                    "林夏也在图书馆阅览大厅里，可以先和她打招呼说明读书会改址的情况。",
                ],
                {"林夏": "社团读书会搭档，常一起讨论书单", "周宁": "读书会共同负责人", "孙可": "在静谧研习隔间常碰面的学长"},
                [(90000, "library-carrel")],
            ),
            (
                "lin-xia", "林夏", "library-desk-2", "student-2", "core",
                "喜欢文学与咖啡的计算机系女生，做事有条理，但收到重要变更消息后会果断调整自己的行程。",
                ["科幻与文学阅读", "手冲咖啡", "社团读书会"],
                ["按时参加今天的社团读书会，如果听说场地有变动就立刻改道去新场地"],
                [
                    "我计划稍后前往活动室社团圆桌（activity-table）参加社团读书会，听说大家原本约在那里。",
                ],
                {"陈宇": "读书会联络人，消息很可靠", "周宁": "社团干事", "孙可": "图书馆熟人"},
                [(15000, "activity-table")],
            ),
            (
                "zhou-ning", "周宁", "activity-table", "student-3", "core",
                "认真负责的学生活动中心干事，正在活动室整理社团物资，关心读书会和校园社团动态。",
                ["社团统筹", "海报设计", "阅读"],
                ["整理活动室圆桌的社团物资，并留意有没有同学来参加读书会或带来最新消息"],
                [
                    "我在活动室社团圆桌（activity-table）整理读书会讲义，但刚才物业说这里等会儿要检修电路。",
                ],
                {"陈宇": "读书会组织搭档", "林夏": "热心社员"},
                [],
            ),
            (
                "sun-ke", "孙可", "library-carrel", "student-7", "core",
                "安静专注的研一学生，习惯在图书馆静谧研习隔间写论文笔记，也乐意与爱看书的同学简短交流。",
                ["学术阅读", "文献笔记", "静谧自习"],
                ["在静谧研习隔间整理读书笔记，有同学过来讨论时友好接待"],
                [
                    "图书馆静谧研习隔间（library-carrel）今天很安静，空位充足，适合开小型读书讨论。",
                ],
                {"陈宇": "经常借书交流的学弟", "林夏": "同校读书会成员"},
                [],
            ),
            (
                "li-mu", "李沐", "cafeteria-table-1", "student-4", "core",
                "外向好奇的校园新媒体记者，喜欢在食堂和广场和同学聊天打听新鲜事。",
                ["校园新闻", "摄影", "人物采访"],
                ["在食堂吃完简餐后去发现校园里有趣的社团活动并记录下来"],
                [
                    "今天想找一条有趣的校园社团动态写进校报，听说广场或图书馆附近常有活动。",
                ],
                {"王悦": "摄影社好友，经常搭档采风"},
                [(35000, "library-desk-1")],
            ),
            (
                "wang-yue", "王悦", "cafeteria-counter", "student-5", "core",
                "开朗热情的校园摄影社成员，喜欢拉上朋友一起去中心广场拍照打卡。",
                ["校园摄影", "美食探索", "户外活动"],
                ["把中心广场喷泉长椅（plaza-fountain）的摄影社打卡活动告诉李沐，并约他一起过去"],
                [
                    "摄影社刚在中心广场喷泉长椅（plaza-fountain）搭好打卡展板，我想叫上在食堂的李沐一起去拍素材。",
                ],
                {"李沐": "校园记者好友，喜欢一起跑活动现场"},
                [(45000, "plaza-fountain")],
            ),
            (
                "zhao-hang", "赵航", "seminar-table", "student-6", "background",
                "作息规律的自动化专业学生，平时按课表往返研讨室与图书馆书架区。",
                ["实验报告", "专业文献"],
                ["按日程去图书馆期刊书架区查阅资料"],
                [],
                {},
                [(20000, "library-stacks")],
            ),
            (
                "xu-an", "许安", "dorm-lounge", "student-8", "background",
                "随和低调的宿舍楼同学，通常按固定时间去食堂就餐。",
                ["音乐", "食堂美食"],
                ["按日程前往食堂东区餐桌吃午饭"],
                [],
                {},
                [(10000, "cafeteria-table-2")],
            ),
        ]
        agents = [
            {
                "agent_id": identifier,
                "name": name,
                "biography": biography,
                "interests": interests,
                "goals": goals,
                "initial_location_id": source,
                "tier": tier,
                "sprite_key": sprite_key,
                "initial_memories": initial_memories,
                "relationships": relationships,
                "schedule": [
                    {
                        "schedule_id": f"{identifier}-{index + 1}",
                        "at_sim_time_ms": time,
                        "target_location_id": target,
                    }
                    for index, (time, target) in enumerate(schedule)
                ],
            }
            for (
                identifier, name, source, sprite_key, tier,
                biography, interests, goals, initial_memories, relationships, schedule,
            ) in hybrid_specs
        ]
        return validate_config({
            "schema_version": 3,
            "name": "校园智能体涌现演示 v3（混合模型）",
            "seed": 7,
            "map_id": manifest.map_id,
            "simulation_mode": "hybrid",
            "budget": {
                "max_model_requests": 600,
                "max_input_tokens_per_call": 3000,
                "max_output_tokens_per_call": 450,
            },
            "perception": {
                "vision_radius_tiles": 6,
                "attention_bandwidth": 6,
                "encounter_cooldown_ms": 45000,
            },
            "dialogue": {
                "max_turns": 4,
                "turn_duration_ms": 4000,
                "max_message_chars": 160,
            },
            "locations": locations,
            "routes": [],
            "agents": agents,
            "activities": [
                {
                    "activity_id": "reading-club",
                    "name": "社团读书会",
                    "location_id": "library-carrel",
                    "starts_at_ms": 30000,
                    "ends_at_ms": 180000,
                },
                {
                    "activity_id": "photo-walk",
                    "name": "摄影社广场打卡",
                    "location_id": "plaza-fountain",
                    "starts_at_ms": 20000,
                    "ends_at_ms": 180000,
                },
            ],
        })

    agent_specs = [
        ("chen-yu", "陈宇", "lecture-seats-front", "student-1", [(5000, "activity-table")]),
        ("lin-xia", "林夏", "library-desk-1", "student-2", []),
        ("zhou-ning", "周宁", "activity-table", "student-3", []),
        ("li-mu", "李沐", "cafeteria-table-1", "student-4", [(10000, "library-desk-2")]),
        ("wang-yue", "王悦", "dorm-lounge", "student-5", [(0, "cafeteria-counter")]),
        ("zhao-hang", "赵航", "seminar-table", "student-6", [(20000, "library-stacks")]),
        ("sun-ke", "孙可", "library-desk-2", "student-7", []),
        ("xu-an", "许安", "activity-corner", "student-8", [(15000, "dorm-room-a")]),
    ]
    agents = [
        {
            "agent_id": identifier,
            "name": name,
            "biography": f"校园成员{name}",
            "interests": ["阅读", "校园活动"],
            "goals": ["在校园中开展学习与交流"],
            "initial_location_id": source,
            "tier": "core",
            "sprite_key": sprite_key,
            "initial_memories": [],
            "relationships": {},
            "schedule": [
                {
                    "schedule_id": f"{identifier}-{index + 1}",
                    "at_sim_time_ms": time,
                    "target_location_id": target,
                }
                for index, (time, target) in enumerate(schedule)
            ],
        }
        for identifier, name, source, sprite_key, schedule in agent_specs
    ]
    return validate_config({
        "schema_version": 3,
        "name": "校园格子地图演示 v3",
        "seed": 7,
        "map_id": manifest.map_id,
        "simulation_mode": "rule",
        "budget": {
            "max_model_requests": 2000,
            "max_input_tokens_per_call": 3000,
            "max_output_tokens_per_call": 400,
        },
        "perception": {
            "vision_radius_tiles": 6,
            "attention_bandwidth": 6,
            "encounter_cooldown_ms": 60000,
        },
        "dialogue": {
            "max_turns": 4,
            "turn_duration_ms": 4000,
            "max_message_chars": 160,
        },
        "locations": locations,
        "routes": [],
        "agents": agents,
        "activities": [
            {
                "activity_id": "reading-club",
                "name": "社团读书会",
                "location_id": "activity-table",
                "starts_at_ms": 60000,
                "ends_at_ms": 120000,
            }
        ],
    })
