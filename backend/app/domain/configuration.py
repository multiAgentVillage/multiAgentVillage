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


def default_v3_config(preset: Literal["demo8"] = "demo8") -> dict:
    if preset != "demo8":
        raise ConfigurationError(f"当前阶段暂不支持预设 {preset}", ("preset",))
    manifest = load_map_manifest("campus-grid-v1")
    locations = [
        {
            "location_id": spot.location_id,
            "name": spot.name,
            "position": {"x": spot.position.x, "y": spot.position.y},
            "capacity": spot.capacity,
        }
        for spot in manifest.spots
    ]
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
