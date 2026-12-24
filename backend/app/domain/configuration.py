"""Pure W2/v3 configuration validation and campus templates."""
from copy import deepcopy
import hashlib
from collections.abc import Callable
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, StrictBool, StrictInt, StrictStr, ValidationError

from app.domain.contract_types import ContractModel, Identifier, NonNegativeInt, PositiveInt
from app.domain.campus_clock import CampusClock, MealHours, TSINGHUA_MEALS_V1
from app.domain.maps import MapNotFoundError, load_map_manifest
from app.domain.world_objects.settings import ObjectSettings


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


class LegacyActivityConfig(ContractModel):
    activity_id: BoundedId
    name: Name
    location_id: BoundedId
    starts_at_ms: NonNegativeInt
    ends_at_ms: NonNegativeInt


class ActivityConfig(LegacyActivityConfig):
    activity_type: Literal["hosted", "open"] | None = None
    description: Annotated[str, Field(max_length=300)] | None = None
    host_agent_id: BoundedId | None = None
    participant_location_ids: Annotated[tuple[BoundedId, ...], Field(min_length=1)] | None = None


class CampusConfig(ContractModel):
    schema_version: Literal[2]
    name: Name
    seed: StrictInt
    locations: Annotated[tuple[LocationConfig, ...], Field(min_length=5, max_length=5)]
    routes: tuple[RouteConfig, ...]
    agents: Annotated[tuple[AgentConfig, ...], Field(min_length=8, max_length=8)]
    activities: Annotated[tuple[LegacyActivityConfig, ...], Field(min_length=1, max_length=1)]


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
    tier: Literal["core", "background", "player"] = "core"
    sprite_key: Annotated[StrictStr, Field(min_length=1, max_length=64)] = "default"
    initial_memories: Annotated[
        tuple[Annotated[StrictStr, Field(min_length=1, max_length=300)], ...],
        Field(max_length=20),
    ] = ()
    relationships: dict[BoundedId, Annotated[StrictStr, Field(min_length=1, max_length=200)]] = Field(
        default_factory=dict,
    )


class PersonalAccess(ContractModel):
    owner: Annotated[StrictStr, Field(pattern=r"^[a-f0-9]{64}$")]
    version: Annotated[StrictStr, Field(pattern=r"^[a-f0-9]{32}$")]
    preset: Literal["deepseek", "openai", "qwen"]


class CognitionConfig(ContractModel):
    version: Literal[1] = 1
    budget_days: Annotated[int, Field(strict=True, ge=1, le=100000)] = 1


class CampusV3Config(ContractModel):
    cognition: CognitionConfig | None = None
    world_objects: ObjectSettings | None = None
    model_access: PersonalAccess | None = None
    campus_clock: CampusClock | None = None
    meal_hours: MealHours | None = None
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
        if result["cognition"] is None:
            result.pop("cognition")
        elif not result["campus_clock"] or result["simulation_mode"] != "hybrid":
            raise ConfigurationError("多轮认知需要校园时钟与混合模式", ("cognition",))
        if result["world_objects"] is None:
            result.pop("world_objects")
        if result["model_access"] is None:
            result.pop("model_access")
        elif result["simulation_mode"] != "hybrid":
            raise ConfigurationError("纯规则实验不可绑定模型")
        if result["meal_hours"] is None:
            result.pop("meal_hours")
        if result["campus_clock"] is None:
            result.pop("campus_clock")
        else:
            clock = CampusClock.model_validate(result["campus_clock"])
            for idx, actor in enumerate(result["agents"]):
                if len(actor["schedule"]) > 64:
                    raise ConfigurationError("最多保留64条日程", ("agents", idx, "schedule"))
                for entry in actor["schedule"]:
                    clock.now(entry["at_sim_time_ms"])
            for activity in result["activities"]:
                clock.now(activity["ends_at_ms"])
    except OverflowError as error:
        raise ConfigurationError("校园时间超出日历范围") from error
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

    players = [a for a in result["agents"] if a["tier"] == "player"]
    if any(not a["name"].strip() for a in players):
        raise ConfigurationError("玩家姓名不能为空", ("agents",))
    if len(players) > 1 or any(a["schedule"] for a in players):
        raise ConfigurationError("仅支持一名玩家，玩家不能设置自动日程", ("agents",))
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
        if len(agent["relationships"]) > 20:
            raise ConfigurationError("单个角色最多配置20条人际关系", ("agents", index, "relationships"))
        for rel_key, rel_desc in agent["relationships"].items():
            if not rel_desc.strip():
                raise ConfigurationError("关系描述不能为空白文本", ("agents", index, "relationships", rel_key))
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
        for key in list(activity):
            if activity[key] is None:
                del activity[key]
        path = ("activities", index)
        if "activity_type" in activity:
            if not result.get("campus_clock") or activity["starts_at_ms"] >= activity["ends_at_ms"]:
                raise ConfigurationError("新活动需要校园时钟及有效时间窗口", path)
            host = activity.get("host_agent_id")
            if (activity["activity_type"] == "hosted") != bool(host) or (
                host and host not in {a["agent_id"] for a in result["agents"] if a["tier"] != "player"}
            ):
                raise ConfigurationError("主持人配置与活动性质或角色列表不符", (*path, "host_agent_id"))
            main = activity["location_id"]
            places = activity.setdefault("participant_location_ids", [main])
            if len(set(places)) != len(places) or any(
                p not in locations or spots[p].arena_id != spots[main].arena_id for p in places
            ):
                raise ConfigurationError("参与地点须在同一区域内且不能重复", (*path, "participant_location_ids"))
        elif "host_agent_id" in activity or "participant_location_ids" in activity:
            raise ConfigurationError("请先指定活动性质", path)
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
    if "model_access" in config:
        raise ConfigurationError("实验模板不能设置运行凭据")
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
            "shen-zhixing", "沈知行", "zhaolan-prof-1-bed", "student-1",
            "清华建筑与人文学院教授，居住在照澜园西苑，长期研究清华大学早期建筑与园林美学，温和博学且乐于启发后辈。",
            ["建筑史", "清华园林", "古典文献", "跨学科对话"],
            ["与师生交流早期校园建筑与园林的空间历史"],
            ["我喜欢和同学们交流建筑与园林。"],
            {"陆明远": "照澜园近邻与跨学科合作教授", "孙可": "建筑系博士生", "林夏": "常来请教古典文献的人文系硕士生"},
            "习惯晨读，三餐规律，晚间整理讲稿。",
        ),
        (
            "lu-mingyuan", "陆明远", "zhaolan-prof-2-bed", "student-2",
            "清华计算机与人工智能系教授，居住在照澜园东苑，思维敏锐务实，关注多智能体系统与人机协作。",
            ["人工智能", "多智能体系统", "学术研讨", "手冲咖啡"],
            ["与陈宇、沈知行探讨多智能体仿真实验"],
            ["我关注人机协作研究。"],
            {"沈知行": "照澜园近邻与跨学科合作教授", "陈宇": "计算机系直博生", "苏晴": "计算机系优秀本科生"},
            "科研繁忙时晚睡，喜欢午后喝咖啡。",
        ),
        (
            "zhou-ning", "周宁", "dorm-counselor-101-bed", "student-3",
            "紫荆学生宿舍楼驻楼辅导员，居住在一楼 101 办公室单间，细心亲和，熟悉楼里每位本科生和研博生的近况。",
            ["学生联络", "活动统筹", "心理谈心", "校园公益"],
            ["巡查紫荆楼与大草坪，关心同学们的状态"],
            ["我熟悉紫荆宿舍的同学。"],
            {"陈宇": "热心帮忙的研博骨干", "李沐": "301 宿舍活跃的新闻记者", "苏晴": "302 宿舍学委"},
            "早起巡楼，晚间常在宿舍与学生交流。",
        ),
        (
            "chen-yu", "陈宇", "dorm-grad-201-bed", "student-4",
            "计算机系博士生，住在紫荆楼研博 201 单间，做事条理清晰，研究算法与人文的交叉问题。",
            ["多智能体研究", "开源工具", "学术分享", "读书会"],
            ["整理实验数据，与导师交流研究进度"],
            ["老馆研习间适合核对实验数据。"],
            {"陆明远": "博士导师", "林夏": "同楼研博好友", "苏晴": "常请教科研问题的本科生"},
            "常早起做实验，有时熬夜调试。",
        ),
        (
            "lin-xia", "林夏", "dorm-grad-202-bed", "student-5",
            "人文学院硕士生，住在紫荆楼研博 202 单间，热爱现当代文学与水木荷塘风景。",
            ["现当代文学", "诗歌朗诵", "荷塘漫步", "手冲咖啡"],
            ["查阅诗歌选集，练习朗诵与写生"],
            ["我喜欢在荷塘边读诗。"],
            {"沈知行": "常请教的人文系教授", "陈宇": "同楼研博好友", "王悦": "一起写生的本科生"},
            "喜欢安静的早晨，午间常小憩。",
        ),
        (
            "sun-ke", "孙可", "dorm-grad-203-bed", "student-6",
            "建筑学院博士生，住在紫荆楼研博 203 单间，沉稳专注，随身携带速写本测绘二校门与大礼堂尺度。",
            ["历史建筑测绘", "校园速写", "文献检索", "园林摄影"],
            ["借阅建筑图录，观察二校门的空间尺度"],
            ["我常随身携带速写本。"],
            {"沈知行": "博士导师", "宋琪": "对工业与建筑设计都感兴趣的本科生"},
            "偏好傍晚散步，夜里整理材料。",
        ),
        (
            "li-mu", "李沐", "dorm-301-beds", "student-7",
            "301 宿舍本科生，校园新媒体与校报活跃记者，好奇心强，喜欢拿着相机穿梭在紫荆食堂、大草坪和荷塘之间采风。",
            ["校园新闻", "纪实摄影", "人物专访", "美食打卡"],
            ["采访同学，拍摄校园生活纪实素材"],
            ["我正在整理校园生活纪实。"],
            {"王悦": "301 同寝室兼摄影搭档", "周宁": "紫荆宿舍辅导员", "顾泽": "校刊文字搭档"},
            "采访时作息灵活，常与同学约饭。",
        ),
        (
            "wang-yue", "王悦", "dorm-301-beds", "student-8",
            "301 宿舍本科生，美术与视觉设计爱好者，性格开朗，喜欢边喝拿铁边在水木荷塘与银杏大道写生。",
            ["水彩写生", "海报视觉", "咖啡文化", "校园漫步"],
            ["探索水彩配色，记录荷塘风景"],
            ["我常用水彩记录风景。"],
            {"李沐": "301 室友与采风搭档", "林夏": "爱好文学的学姐"},
            "早餐后喜欢采风，晚间画画。",
        ),
        (
            "zhao-hang", "赵航", "dorm-301-beds", "student-9",
            "301 宿舍本科生，自动化系大三学生，作息规律踏实，课余热衷机器人控制和图书馆刷题。",
            ["控制理论", "嵌入式硬件", "图书馆自习", "长跑"],
            ["整理控制实验报告"],
            ["我喜欢在图书馆刷题。"],
            {"何然": "经常一起刷题的 302 同学", "许安": "301 室友"},
            "早睡早起，习惯饭后散步。",
        ),
        (
            "xu-an", "许安", "dorm-301-beds", "student-10",
            "301 宿舍本科生，吉他与校园民谣社成员，性格随和幽默，常在宿舍起居厅和大草坪弹唱放松。",
            ["民谣吉他", "音频制作", "大草坪晒太阳", "社团演出"],
            ["练习和弦，在校园里寻找创作灵感"],
            ["散步常带给我旋律灵感。"],
            {"赵航": "301 室友", "白露": "同样活跃于文艺社团的 303 同学"},
            "偶尔晚起，傍晚练琴。",
        ),
        (
            "su-qing", "苏晴", "dorm-302-beds", "student-11",
            "302 宿舍本科生，计算机系学委，逻辑严密又热心助人，正准备加入陆明远教授的本科生科研计划。",
            ["算法竞赛", "系统架构", "学术研讨", "咖啡社交"],
            ["完成专业课学习，了解本科科研机会"],
            ["我希望加入陆明远教授的课题组。"],
            {"陆明远": "心仪的本科生科研导师", "陈宇": "计算机系博士生学长", "顾泽": "302 室友"},
            "晨间复习，按时进餐。",
        ),
        (
            "gu-ze", "顾泽", "dorm-302-beds", "student-12",
            "302 宿舍本科生，中文系大二学生兼校刊副主编，语气温和健谈，喜欢在咖啡角沙发和老馆阅读角构思特稿。",
            ["校刊编辑", "人文随笔", "咖啡茶话", "古典文学"],
            ["约稿整理选题，与同学交流书单"],
            ["我正在为校刊收集选题。"],
            {"李沐": "校报摄影记者", "苏晴": "302 室友", "唐墨": "常讨论历史书单的 303 同学"},
            "喜欢睡前阅读，偶尔熬夜写作。",
        ),
        (
            "he-ran", "何然", "dorm-302-beds", "student-13",
            "302 宿舍本科生，物理系学生，专注严谨，习惯在老馆静谧研习间推导公式并偶尔去大草坪散步放空。",
            ["理论物理", "数学推导", "安静自习", "观星"],
            ["完成量子力学作业"],
            ["老馆适合独立思考。"],
            {"赵航": "常一起讨论数理问题的同学", "沈一": "302 室友"},
            "午饭后常休息，晚上习惯独自推演。",
        ),
        (
            "shen-yi", "沈一", "dorm-302-beds", "student-14",
            "302 宿舍本科生，电子工程系大二学生，充满活力，喜欢先在紫荆食堂补充能量再去大草坪和学堂活动。",
            ["芯片设计", "电子DIY", "食堂探索", "户外散步"],
            ["探索特色窗口，和同学交流电子制作"],
            ["我喜欢动手组装电路。"],
            {"何然": "302 室友", "宋琪": "一起做硬件外壳设计的同学"},
            "早起锻炼，偏好早点吃晚饭。",
        ),
        (
            "song-qi", "宋琪", "dorm-303-beds", "student-15",
            "303 宿舍本科生，工业与交互设计专业，审美敏锐，喜欢观察校园里的光影、建筑曲线与人们的动线。",
            ["交互设计", "产品草图", "荷塘摄影", "咖啡社交"],
            ["观察校园水景寻找设计灵感"],
            ["荷塘水景是很好的配色参考。"],
            {"孙可": "经常交流建筑美学的博士生", "唐墨": "303 室友", "白露": "303 室友"},
            "设计忙时晚睡，喜欢下午茶。",
        ),
        (
            "tang-mo", "唐墨", "dorm-303-beds", "student-16",
            "303 宿舍本科生，历史系大三学生，博闻强记，热爱研究清华校史、二校门旧闻与老馆善本。",
            ["校史研究", "近现代史", "旧书收藏", "银杏漫步"],
            ["检索校史档案，研究二校门旧闻"],
            ["老馆藏有校史资料。"],
            {"沈知行": "十分敬仰的历史建筑学者", "顾泽": "校刊历史专栏约稿人", "宋琪": "303 室友"},
            "早起查阅资料，晚饭后散步。",
        ),
        (
            "bai-lu", "白露", "dorm-303-beds", "student-17",
            "303 宿舍本科生，外语与话剧社成员，表达流利富有感染力，喜欢在大礼堂观演并在银杏大道朗读。",
            ["舞台表演", "双语主持", "银杏散步", "人文讲座"],
            ["练习舞台发声和双语台词"],
            ["我喜欢在银杏大道朗读。"],
            {"许安": "文艺社团好友", "宋琪": "303 室友", "唐墨": "303 室友"},
            "排练后偶尔吃夜宵，早晨喜欢慢慢醒来。",
        ),
    ]

    clock = CampusClock()
    agents = []
    for (identifier, name, bed, sprite_key, biography, interests, goals,
         initial_memories, relationships, habit) in specs:
        agents.append({
            "agent_id": identifier, "name": name,
            "biography": f"{biography}住所为{manifest.spot(bed).name}（{bed}）。{habit}",
            "interests": interests, "goals": goals, "initial_location_id": bed,
            "tier": "core", "sprite_key": sprite_key, "schedule": [],
            "initial_memories": initial_memories if simulation_mode == "hybrid" else [],
            "relationships": relationships if simulation_mode == "hybrid" else {},
        })

    is_hybrid = simulation_mode == "hybrid"
    return validate_config({
        "schema_version": 3,
        "campus_clock": clock.model_dump(),
        **({"cognition": {"version": 1, "budget_days": 1}} if is_hybrid else {}),
        "meal_hours": TSINGHUA_MEALS_V1.model_dump(mode="json"),
        "name": "清华园 17 人全核心（混合模型）" if is_hybrid else "清华园 17 人全核心（纯规则）",
        "seed": 7,
        "map_id": manifest.map_id,
        "simulation_mode": simulation_mode,
        "budget": {
            "max_model_requests": 2000 if is_hybrid else 0,
            "max_input_tokens_per_call": 8000,
            "max_output_tokens_per_call": 2048 if is_hybrid else 400,
        },
        "perception": {
            "vision_radius_tiles": 6,
            "attention_bandwidth": 6,
            "encounter_cooldown_ms": 50000,
        },
        "dialogue": {
            "max_turns": 4,
            "turn_duration_ms": 1500,
            "max_message_chars": 160,
        },
        "locations": locations,
        "routes": [],
        "agents": agents,
        "activities": [
            {
                "activity_id": "tsinghua-lecture",
                "activity_type": "hosted",
                "description": "从二校门和老馆探讨建筑空间与校园历史。",
                "participant_location_ids": ["auditorium-seats", "auditorium-hearth"],
                "host_agent_id": "shen-zhixing",
                "name": "大礼堂前沿跨学科讲座",
                "location_id": "auditorium-stage",
                **clock.window(540, 630),
            },
            {
                "activity_id": "lotus-poetry-salon",
                "activity_type": "hosted",
                "description": "在荷塘边交流秋日诗歌、写生与观察。",
                "participant_location_ids": ["lotus-pavilion", "lotus-stone-bridge", "lotus-shore-bench"],
                "host_agent_id": "lin-xia",
                "name": "荷塘月色秋日诗会与写生",
                "location_id": "lotus-pavilion",
                **clock.window(1140, 1230),
            },
            {
                "activity_id": "xuetang-ai-seminar",
                "activity_type": "hosted",
                "description": "探讨多智能体仿真中的人文问题与研究方法。",
                "participant_location_ids": ["xuetang-seminar-table"],
                "host_agent_id": "lu-mingyuan",
                "name": "清华学堂 AI 与人文研讨会",
                "location_id": "xuetang-seminar-table",
                **clock.window(840, 930),
            },
            {
                "activity_id": "zijing-coffee-chat",
                "activity_type": "open",
                "description": "自由交换读书心得与校园见闻，可独自小坐。",
                "participant_location_ids": ["canteen-coffee-lounge", "canteen-coffee-bar"],
                "name": "紫荆咖啡角学术茶话会",
                "location_id": "canteen-coffee-lounge",
                **clock.window(870, 960),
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
