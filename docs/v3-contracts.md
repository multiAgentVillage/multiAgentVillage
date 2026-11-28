# v3 冻结技术契约：格子空间、斯坦福完整动作、认知提示词与 25 人并发

> 本文件冻结 Stage 1 至 Stage 4 的全部数据、接口、事件、Prompt 与并发契约，并保证与既有 `schema_version=1/2`、14 张 ORM 表（既有迁移 `0002_core_schema` + `0003_w2_runtime` + `0004_v3_interaction`，Stage 3 增量扩展 `0005_memory_embeddings`）及未来 W5 只读回放（Memento）完全兼容。
> 实现者（含所有 AI Agent）不得擅自重命名已冻结字段或绕过权威写入边界。

---

## 1. 版本兼容总原则

| `config.schema_version` | 地图模型 | 角色数量 | 决策模式 | 兼容策略 |
| --- | --- | --- | --- | --- |
| `1`（历史 W1） | 固定 5 地点（含操场），无路线 | 8 | 仅通知观察 | 只读保留，不可用新编辑器修改 |
| `2`（W2 基线） | 固定 5 地点 + 6 条双向折线 | 8 | `rule` | 完全保留既有测试与只读/运行能力，不改写旧快照 |
| `3`（v3 当前目标） | 静态 Tiled 格子地图（`map_id` 引用）+ 后端 A\* | 1–50（目标 25） | `rule` 或 `hybrid` | 本文档冻结的全部新能力均在 `schema_version=3` 生效 |

- **命令与事件信封**继续保持 `schema_version=1`，沿用既有 `CommandEnvelope`、`DomainEvent`、`FrozenJsonObject`、字符串 ID（`<= 128` 字符）与 UTC 时间规范。
- 严禁修改已发布的 `0001_baseline.py`、`0002_core_schema.py`、`0003_w2_runtime.py`、`0004_v3_interaction.py`。

---

## 2. 静态格子地图资产契约（Stage 1 `4A` & Stage 2 `4B`）

为避免把数千个瓦片网格写入 `runs.config_snapshot` 并随 `/runs/{id}/state` 高频轮询，格子地图采用**前后端共享静态资产 + `map_id` 引用**设计。

### 2.1 资产目录与公开接口
- 后端读取目录：`backend/app/assets/maps/<map_id>/manifest.json`（及同目录 `collision.json` / `arena_grid.json` 或内嵌于 manifest）。
- 前端读取目录：`frontend/public/maps/<map_id>/tiled.json`（Tiled 导出标准 JSON）与对应合规瓦片 PNG / 角色精灵图 PNG。
- 新增公开只读接口：
  - `GET /maps` → `{items: [{map_id, version, name, width_tiles, height_tiles, tile_size_px}]}`
  - `GET /maps/{map_id}` → 返回地图 manifest（含 `sectors`、`arenas`、`spots` 与前端 Tiled 资源路径 `tiled_map_url`，**不包含完整碰撞矩阵时也可独立提供轻量视图**；前端从 `tiled_map_url` 加载完整瓦片层）
  - `GET /templates/campus-v3` → 返回 v3 模板（支持 query 参数 `?preset=demo8|demo8_hybrid|town25`：默认 `demo8` 保留 `simulation_mode="rule"` 纯规则兼容基线；Stage 3 新增 `demo8_hybrid` 提供 8 人 `6 core + 2 background` 差异化人设、人物关系与初始私有线索信息差；Stage 4 补齐 25 人 `town25` 预设）

### 2.2 `manifest.json` 冻结字段
```json
{
  "map_id": "campus-grid-v1",
  "version": 1,
  "name": "校园格子地图 v1",
  "tile_size_px": 32,
  "width_tiles": 60,
  "height_tiles": 40,
  "ms_per_tile": 350,
  "tiled_map_url": "/maps/campus-grid-v1/tiled.json",
  "sectors": [
    {"sector_id": "library", "name": "图书馆"}
  ],
  "arenas": [
    {"arena_id": "library-hall", "sector_id": "library", "name": "图书馆阅览大厅", "indoor": true}
  ],
  "spots": [
    {
      "location_id": "library-desk-1",
      "name": "图书馆靠窗书桌",
      "sector_id": "library",
      "arena_id": "library-hall",
      "object_name": "靠窗书桌",
      "tile": {"x": 24, "y": 12},
      "position": {"x": 784.0, "y": 400.0},
      "capacity": 4,
      "default_tags": ["study", "quiet"]
    }
  ],
  "collision_grid": [[1, 1, 0]],
  "arena_grid": [[null, null, "library-hall"]]
}
```

### 2.3 坐标系与不变量
1. **统一像素坐标与格子坐标换算**：格子 `(tile_x, tile_y)` 的中心像素坐标固定为 `x = (tile_x + 0.5) * tile_size_px`，`y = (tile_y + 0.5) * tile_size_px`。前后端统一使用该像素坐标系，Phaser/PixiJS 世界坐标与 `segments[].path` 零换算误差。
2. **碰撞与区域网格维度**：`collision_grid`（`0`=可通行，`1`=阻挡）与 `arena_grid`（每格对应的 `arena_id` 或 `null`）尺寸严格为 `height_tiles × width_tiles`。所有 `spots[].tile` 必须是可通行格且具有非空 `arena_id`，且所有 `spots` 彼此连通。
3. **1:1 映射到 `location_states` 表**：每个 `spot.location_id` 在创建 Run 时写入 `location_states` 表（复用既有复合外键 `agent_states.(run_id, location_id)`）。`LocationState.state` JSONB 固定保存：
   ```json
   {
     "position": {"x": 784.0, "y": 400.0},
     "tile": {"x": 24, "y": 12},
     "sector_id": "library",
     "arena_id": "library-hall",
     "object_name": "靠窗书桌",
     "notes": [
       {"note_id": "note-...", "author_agent_id": "agent-...", "text": "门口贴着：读书会改到图书馆", "sim_time_ms": 12000}
     ]
   }
   ```
   - `notes` 仅保留最新 20 条，按写入顺序排列；任何环境状态变更必须递增 `LocationState.resource_version`。

---

## 3. 配置模型 `schema_version=3` 冻结契约（Stage 1 `4A`）

### 3.1 顶层结构
```json
{
  "schema_version": 3,
  "name": "校园多智能体小镇",
  "seed": 7,
  "map_id": "campus-grid-v1",
  "simulation_mode": "hybrid",
  "budget": {
    "max_model_requests": 2000,
    "max_input_tokens_per_call": 3000,
    "max_output_tokens_per_call": 400
  },
  "perception": {
    "vision_radius_tiles": 6,
    "attention_bandwidth": 6,
    "encounter_cooldown_ms": 60000
  },
  "dialogue": {
    "max_turns": 4,
    "turn_duration_ms": 4000,
    "max_message_chars": 160
  },
  "locations": [],
  "routes": [],
  "agents": [],
  "activities": []
}
```

### 3.2 关键校验规则
- `map_id` 必须命中已注册的静态地图；`locations` 数量 `1..200` 且全部 `location_id` 必须存在于该地图 `spots` 中；`routes` 在 v3 固定为空数组 `[]`。
- `agents` 数量 `1..50`（Stage 3 验证 4–8 人，Stage 4 承载 25 人）；`activities` 数量 `0..20`。
- `AgentConfig` 在既有字段基础上新增可选 v3 字段（向后兼容默认值）：
  - `tier: "core" | "background"`（默认 `"core"`；`"background"` 角色日常优先走规则日程，仅在被直接 `TALK` 或定向通知时才触发模型决策，用于 25 人成本控制）
  - `sprite_key: str`（默认 `"default"`，对应前端精灵图素材键）
  - `initial_memories: list[str]`（每条 `1..300` 字符，最多 20 条；在首次 `RunStarted` 事件被 `cognition` 消费时以 `source_event_id = RunStarted.event_id`、`sim_time_ms = 0`、基线 `importance = 6`、`topics = ["initial"]` 幂等写入 `memories`，用于在开局注入角色初始私有线索/信息差）
  - `relationships: dict[str, str]`（键为实验内其他角色名称或 ID，值为简短关系描述，仅向该角色自身 Prompt 暴露）
- 创建 Run 时，A/平台将 `config.budget` 同步写入 `runs` 表既有的 `max_model_requests`、`max_input_tokens_per_call`、`max_output_tokens_per_call` 列（无需新增预算表列）。
- `AgentState.position` JSONB 统一存储：
  ```json
  {"x": 784.0, "y": 400.0, "tile_x": 24, "tile_y": 12, "arena_id": "library-hall"}
  ```
  （旧代码只读 `x`/`y` 完全兼容；后端视野与前端四向朝向直接消费 `tile_x/tile_y/arena_id`。）

---

## 4. 后端 A\* 寻路与 `segments` 复用契约（Stage 1 `4A`）

1. **确定性 4 邻域正交 A\***：在 `collision_grid` 上仅允许上下左右 4 方向移动（禁止斜穿墙角，天然匹配像素角色四向行走帧动画），优先队列排序键固定为 `(f_score, g_score, y, x)`，确保相同起终点 100% 确定性。
2. **共线拐点压缩**：将连续同方向的格子序列压缩为起止点与拐角顶点列表 `path = [{x, y}, ...]`，封装进现有 `ActionSegment` 结构：
   ```json
   [{"route_id": "grid:campus-grid-v1", "path": [{"x": 112.0, "y": 112.0}, {"x": 240.0, "y": 112.0}], "duration_ms": 1400}]
   ```
   其中 `duration_ms = max(1, tile_steps * ms_per_tile)`。
3. **中途转向（Redirect）**：若角色在 `MOVE` 途中被新 `MOVE` 替换，将当前插值位置吸附至最近可通行格，从该格重新 A\* 至新目标，发出 `ActionInterrupted` + `ActionStarted(replaces_action_id=...)`；`action_position()` 与前端 `map-motion.ts` 无需重写核心插值算法。

---

## 5. 世界动作完备化与事件契约（Stage 1 `2`）

现有数据库约束 `ck_agent_states_action_type` 已包含全部 4 种动作：`MOVE`、`TALK`、`WAIT`、`JOIN_ACTIVITY`。通过扩展 `ActionProposal` 与 `action_payload` 覆盖斯坦福小镇的全部角色行动语义，**不新增冗余动作枚举**。

### 5.1 `ActionProposal` 扩展字段（全部新增字段设默认值，兼容 W2）
```python
class ActionProposal(ContractModel):
    agent_id: Identifier
    action: ActionType                       # MOVE | TALK | WAIT | JOIN_ACTIVITY
    target: Identifier | None                # MOVE -> location_id; TALK -> agent_id; JOIN_ACTIVITY -> activity_id|location_id; WAIT -> None
    source: Literal["model", "rule"]
    summary: StrictStr                       # 简短决策依据（给前端时间线与角色详情展示）
    memory_refs: tuple[Identifier, ...] = ()
    # --- v3 新增可选字段 ---
    message: StrictStr | None = None                 # TALK 必填，1..160 字符纯文本
    end_conversation: StrictBool = False             # TALK 是否自然结束本段对话
    conversation_id: Identifier | None = None        # TALK 延续已有对话时传入，新发起时可为 None
    activity_description: StrictStr | None = None    # WAIT/JOIN_ACTIVITY 自由文本活动描述（<=120字）
    emoji: StrictStr | None = None                   # 头顶视觉气泡图标（<=16字符，如 "☕" / "📚" / "💬"）
    duration_ms: PositiveInt | None = None           # 定时停留时长（WAIT/JOIN_ACTIVITY，上限 300000ms）
    location_note: StrictStr | None = None           # 可选：在当前所在地点留下公开环境痕迹/状态（<=120字）
```

### 5.2 四类动作在 `CampusWorld.propose_action` 的权威校验与执行规则

| 动作 | 权威校验条件（`CampusWorld` 持 `runs` 排他锁） | 接受后状态变更与产出事件 |
| --- | --- | --- |
| **`MOVE`** | `RUNNING`、epoch/plan_version 有效、未过期；目标 `location_id` 存在且 `is_open=True`、A\* 可达。`source="rule"` 仍校验 `schedule_id`；`source="model"` 允许 `schedule_id=None` 自由选址。不处于活跃 `TALK` 发声/听话中或作为刚发言方等待对方回复的回合间隙（回合间隙内待回复方允许主动 `MOVE` 并自动结束该段对话、释放双方锁）。 | `plan_version += 1`；若替换旧移动或静态停留发 `ActionInterrupted`；写入 `action_type="MOVE"` + `segments`；发 `DecisionRecorded` + `ActionStarted`。到期由 `Scheduler` 提 `CompleteAction` → 发 `AgentArrived`。 |
| **`TALK`** | `RUNNING`、epoch/plan_version 有效；`target` 为同 run 其他角色且 `target != actor`；`message` 非空且 `<= max_message_chars`；**空间接近**：双方在同一非空 `arena_id` 且格子距离 `<= vision_radius_tiles`（v2 退化为同 `location_id`）；**双层并发占用**：发起者与接收者均未处于 `MOVE` 或与第三方的活跃/未过期对话（否则拒并返回 `actor_busy` / `target_busy`；静态 `WAIT`/`JOIN_ACTIVITY` 可被搭话优雅中断并发 `ActionInterrupted(reason="conversation_started")`）；轮次 `turn <= dialogue.max_turns` 且对话未结束（否则拒并返回 `dialogue_turn_limit`）。 | `plan_version += 1`；生成或沿用 `conversation_id` 与递增 `turn`（`state["conversations"]` 有界保留最近 20 段）；设置发起者 `action_type="TALK"`（时长 `turn_duration_ms`）并在双方 `state["active_conversation"]` 写入仿真时钟租约 `locked_until_ms`（未结束时为 `ends_at_ms + 25000ms` 防止回合间隙被第三方插话或重叠回合误解锁；终结回合为 `ends_at_ms`，到期 `ActionCompleted` 立即释放，超时则由 `sim_time_ms` 自动防死锁释放且暂停冻结）；发 `DecisionRecorded` + `ActionStarted(type="TALK", ...)` + **`MessageDelivered`**。 |
| **`WAIT`** | 角色当前空闲（或 W2 兼容的到期前 WAIT）。若 `duration_ms is None`：沿用 W2 即时等待逻辑；若 `duration_ms > 0`：创建定时停留活动（如“在书桌前写笔记”），保存 `activity_description`/`emoji`。若带 `location_note` 且 `actor.location_id` 非空，则追加到 `LocationState.state["notes"]` 并递增 `LocationState.resource_version`。 | `plan_version += 1`；即时 WAIT 仅发 `DecisionRecorded`；定时 WAIT 发 `DecisionRecorded` + `ActionStarted(type="WAIT", ...)`，到期 `CompleteAction` → **`ActionCompleted`**。 |
| **`JOIN_ACTIVITY`** | 角色位于活动对应的 `location_id` 或 `arena_id`；活动存在且未取消；可选保存 `activity_description`/`emoji`/`duration_ms`/`location_note`，将 `agent_id` 幂等加入 `Activity.participants`。 | `plan_version += 1`；发 `DecisionRecorded` + `ActionStarted(type="JOIN_ACTIVITY", ...)`，到期 `CompleteAction` → **`ActionCompleted`**。 |

### 5.3 新增与扩充事件 Payload 及 `0004_v3_interaction` 迁移

- **新增 1 个事件枚举**：`EventType.ACTION_COMPLETED = "ActionCompleted"`（区分“移动到达 `AgentArrived`”与“定时停留/对话/活动结束 `ActionCompleted`”）。
- **既有事件启用/冻结 Payload**：
  - `MessageDelivered`（已在 `0002` CHECK 约束内）：
    `{conversation_id, turn, from_agent_id, to_agent_id, message, end_conversation, location_id, arena_id, position, emoji}`
  - `AgentObserved`（已在 `0002` CHECK 约束内）：
    `{agent_id, arena_id, tile, observed_agent_ids, observed_notes}`
  - `ActionStarted`：扩充支持 `type: "MOVE" | "TALK" | "WAIT" | "JOIN_ACTIVITY"`，非 `MOVE` 动作携带 `description`、`emoji`、`target_agent_id`/`activity_id`、`started_at_ms`、`ends_at_ms`。
  - `ActionCompleted`（`0004` 新增）：
    `{agent_id, action_id, type, location_id, arena_id, conversation_id}`
  - `DecisionRecorded`：`source` 放开 `"rule" | "model"`，`action` 放开 `"MOVE" | "TALK" | "WAIT" | "JOIN_ACTIVITY"`，增加 `emoji`、`activity_description`、`message`（可空）。
- **增量迁移 `0004_v3_interaction.py`**（基于 `0003_w2_runtime`，不改动历史迁移）：
  1. 扩展 `events` 表 `ck_events_type` CHECK 约束，加入 `'ActionCompleted'`；
  2. 为 25 人查询新增辅助索引（如 `ix_decision_jobs_run_status(run_id, status)`、`ix_memories_agent_importance(run_id, agent_id, importance)`）。
- **新增领域拒绝码**（写入 `ActionRejected.payload.reason`）：
  - 原有可重试：`stale_plan`、`stale_resource`、`proposal_expired`
  - 原有不可自动重试：`actor_busy`、`stale_epoch`、`run_terminal`、`invalid_schedule`、`invalid_target`、`no_route`、`invalid_action`、`invalid_run_state`
  - v3 新增：`target_busy`、`not_nearby`、`dialogue_turn_limit`、`invalid_message`（均不触发无限自动重评）。

---

## 6. 局部视野感知、记忆检索与统一提示词契约（Stage 3 `1` + `3`）

### 6.1 三层局部视野感知（复刻斯坦福防穿墙逻辑）
1. **启用条件与扫描时机**：仅在 `schema_version=3` 且 `simulation_mode="hybrid"` 时启用周期/到达视野扫描（保持 `schema_version=2` 与 `rule` 模式确定性回归不变量）。在 `AgentArrived` 时以及 `advance_time` 每跨越一个 `1000ms` 仿真时间桶（`sim_time_ms // 1000 > prev_sim_time_ms // 1000`，而非每 250ms）执行视野扫描；`CampusWorld.advance_time` 返回产出事件草稿，由 `CommandProcessor.advance_time` 在同一世界事务内落库 `events` 与 `outbox`。
2. **静止相遇触发与防穿墙判定**：
   - 仅当两角色 `arena_id` 相同且非空、且格子距离 `hypot(dx, dy) <= perception.vision_radius_tiles` 时判定彼此可见（天然防止隔墙透视）；
   - **`AgentObserved` 唤醒门槛**：仅当观察者当前处于静止状态（非 `MOVE` 且未处于活跃 `TALK`/未过期对话锁中），且视距内发现至少一名「未在冷却期内且非 `MOVE`、未与第三方对话的静止邻居」或「尚未记录过的新 `location_note`」时，才更新冷却并产出 `AgentObserved`（避免路过移动角色高频触发 `actor_busy` / `target_busy` 拒绝）；
   - **决策上下文全视野展示**：构造 `DecisionContext.nearby_agents` 时仍完整列出同 `arena_id` 视距内全部可见角色及其状态（`idle | waiting | in_activity | moving | talking`），让模型清晰区分可搭话对象与路过者。
3. **冷却防刷屏与注意力截断**：
   - 在 `AgentState.state["encounter_cooldowns"]` 记录 `{other_agent_id: next_allowed_sim_time_ms}`（`sim_time_ms + perception.encounter_cooldown_ms`）；冷却期内不对同一对角色重复产出 `AgentObserved` 唤醒；
   - 按欧氏距离从近到远排序，最多截取 `perception.attention_bandwidth` 个周围角色与环境 `notes`。

### 6.2 事件观察、记忆写入、迁移 `0005` 与可插拔语义检索（`cognition` 消费组）
- `RULE_EVENTS`（或更名为 `DECISION_EVENTS`）扩展监听：
  `RunStarted`、`RunResumed`、`AgentArrived`、`ActionCompleted`、`ActionRejected`、`RunStopped`、`NoticePublished`、`MessageDelivered`、`AgentObserved`。
- **基线记忆落库规则**（与 `consumer_receipts` 同事务原子提交，幂等 `uuid5`；落库仅写文本与基线重要度，**严禁在消费事务内发起任何外部模型或 Embedding I/O**，保障规则模式、背景角色及降级态可用且不阻塞消费）：
  - 首次 `RunStarted`：将角色配置中的 `initial_memories` 以 `source_event_id = RunStarted.event_id`、`sim_time_ms = 0`、基线 `importance=6`、`topics=["initial"]` 写入 `memories`；
  - `NoticePublished`：写给收件人，基线 `importance=5`，`topics=["notice"]`；
  - `MessageDelivered`：同时写给 `from_agent_id` 与 `to_agent_id`，基线 `importance=7`，`topics=["dialogue", other_agent_id, conversation_id]`；若 `end_conversation=False` 且 `turn < max_turns`，自动为 **`to_agent_id`** 创建下一轮 `DecisionJob`（继承 `correlation_id`）；
  - `AgentObserved`：仅将尚未记录过的新 `location_note` 写入观察者记忆（基线 `importance=4`，`topics=["observation", arena_id]`），并为观察者创建决策任务（受冷却保护）。
- **增量迁移 `0005_memory_embeddings.py`**（基于 `0004_v3_interaction`，严禁修改 `0001`–`0004`）：
  - 为 `memories` 表新增两列可空字段：`embedding: JSONB`（浮点数组 `list[float] | None`）与 `embedding_model: String(200) | None`；不引入 `pgvector`、不更换既有 PostgreSQL 镜像，在内存计算余弦相似度，须通过 `alembic check` 校验。
- **Top-K 三维加权检索与可插拔 Embedding 语义相关性（带自动降级）**：
  - **时间/因果边界与候选窗**：严格限定 `Memory.sim_time_ms <= run.sim_time_ms` 且 `EventRecord.seq <= run.last_seq`（防止未来记忆泄漏，兼容回放），候选窗取满足条件的最近 200 条记忆，默认返回 Top-12 连同 `memory_id` 一并传入 `DecisionContext`；并确保当前触发事件（`source_event_id == job.source_event_id`）新写入的记忆必然进入 `retrieved_memories` 并标记 `is_new=True` 以便个性化打分。
  - **决策前批量惰性补齐（Batch Lazy Embed）**：仅当 `EMBEDDING_ENABLED=true` 且本轮任务需要走 LLM 决策（`model_allowed=True`）时，在数据库事务与世界锁之外发起**单次批量** `/embeddings` 请求，一次性计算「查询文本 + 候选窗内 `embedding IS NULL` 或 `embedding_model != EMBEDDING_MODEL` 的记忆文本（单次上限 `EMBEDDING_BATCH_MAX_TEXTS`，默认 16 条）」，随后在独立短事务回写 `memories.embedding` 与 `memories.embedding_model`（`rule` 模式与常规 `background` 角色零 Embedding 开销，且刚到达的新记忆当轮即具备语义向量）。
  - **查询文本拼装**：按「当前地点/区域名称 + 触发事件/近期对话/通知/周围角色与环境便签摘要 + 角色目标与兴趣」拼装并截断至 `<= 500` 字符。
  - **混合相关性与自动降级**：
    - 综合评分：`score = 0.40 * recency_decay(age_ms) + 0.35 * (importance / 10.0) + 0.25 * relevance`；
    - 当 `EMBEDDING_ENABLED=true`、查询向量有效且该记忆 `embedding` 非空、`embedding_model == EMBEDDING_MODEL` 且维度一致时：`relevance = 0.8 * max(0.0, cosine(query_vec, mem_vec)) + 0.2 * topic_overlap(topics, content, query_terms)`（以语义为主，同时保留人名/地点精确词法锚点）；
    - 当 `EMBEDDING_ENABLED=false`、向量缺失、模型名不一致或 Embedding API 超时/失败时，自动无感退化为 `relevance = topic_overlap(topics, content, query_terms)`；Embedding 请求使用独立短超时（默认 `5.0s`、不重试），**不占用 `runs.max_model_requests` 对话预算**，失败仅写告警日志，不阻断决策任务。

### 6.3 `DecisionContext` 扩充、分层触发与统一 Prompt JSON 协议
- `DecisionContext` 新增可选字段（兼容旧测试默认值）：
  - `biography: str = ""`, `interests: tuple[str, ...] = ()`, `goals: tuple[str, ...] = ()`
  - `relationships: dict[str, str] = {}`
  - `arena_id: str | None = None`, `tile: tuple[int, int] | None = None`
  - `nearby_agents: tuple[NearbyAgentView, ...] = ()`（`{agent_id, name, status, activity_description, distance_tiles}`，`status` 取 `idle | waiting | in_activity | moving | talking`）
  - `nearby_notes: tuple[str, ...] = ()`（当前 `arena_id` 内的公开 `LocationState.state["notes"]`）
  - `active_conversation: ActiveConversationView | None = None`（`{conversation_id, partner_agent_id, partner_name, turn, max_turns, history: [{speaker, message}]}`）
  - `retrieved_memories: tuple[MemoryRefView, ...] = ()`（`{memory_id, sim_time_ms, content, importance, is_new: bool = False}`）
  - `simulation_mode: Literal["rule", "hybrid"] = "rule"`, `agent_tier: Literal["core", "background"] = "core"`
- **模型触发分层（防 25 人烧预算）**：
  - `simulation_mode == "rule"` 或 `LLM_ENABLED == false`：全程 `model_allowed=False`，0 次 Chat LLM 与 0 次 Embedding 调用；
  - `simulation_mode == "hybrid"` 且 `LLM_ENABLED == true`：
    - `background` 角色在无对话/无定向通知的常规日程推进中走 `RuleDecisionStrategy`，仅在被直接 `TALK`（`MessageDelivered`）或收到定向 `NoticePublished` 时升级为 `model_allowed=True`；
    - `core` 角色在 `RunStarted`、`RunResumed`、`AgentArrived`、`ActionCompleted`、`NoticePublished`、`MessageDelivered`、`AgentObserved` 及日程到期唤醒（`wake_due`）时，若预算预留成功则 `model_allowed=True` 调用 `LLMDecisionStrategy`（日程信息作为提示提供给模型，允许自主遵循或偏离）；
    - 任何模型超时、HTTP 错误、JSON 核心校验失败或预算耗尽，必须记录 `model_calls`（不伪造 Token，未知留 `NULL`）并**立即回退 `RuleDecisionStrategy`** 返回合法提案。
- **统一 Prompt JSON 输出契约（四类动作 + 个性化重要度重评）**：
  - 单次模型调用返回严格 JSON 对象（优先启用 `response_format={"type": "json_object"}` 并兼容剥离 Markdown 代码围栏），覆盖全部 4 类动作及可选的 `memory_importance_updates`：
    ```json
    {
      "action": "MOVE | TALK | WAIT | JOIN_ACTIVITY",
      "target": "location_id | agent_id | activity_id | null",
      "summary": "简短决策依据",
      "memory_refs": ["mem-..."],
      "message": "TALK 必填，1..160 字符纯文本",
      "end_conversation": false,
      "conversation_id": "conv-... 或 null",
      "activity_description": "WAIT/JOIN_ACTIVITY 自由活动描述（<=120 字）",
      "emoji": "💬",
      "duration_ms": 20000,
      "location_note": "可选环境便签（<=120 字）",
      "memory_importance_updates": [
        {"memory_id": "mem-...", "importance": 9}
      ]
    }
    ```
  - **动作校验与“核心严格 + 附属宽容”归一化规则**：
    - **核心严格**：`action` 必须为四类枚举之一；`target` 必须精确命中合法 ID 集合（`MOVE` 命中已知开放地点、`TALK` 命中同 run 其他角色、`JOIN_ACTIVITY` 命中合法活动或对应地点、`WAIT` 为 `null`）；`TALK` 的 `message` 去空白后非空。任意核心字段违规即抛 `InvalidModelOutput` 并立即回退规则；
    - **附属宽容**：服务端补全 `agent_id` 与 `source="model"`；若 `TALK` 目标即当前 `active_conversation.partner_agent_id` 且省略 `conversation_id` 则自动补全；过滤不在 `retrieved_memories` 中的幻觉 `memory_refs`；对略超冻结字符上限的 `summary` / `message`（160）/ `activity_description`（120）/ `location_note`（120）/ `emoji`（16）按上限安全截断；若模型输出 `WAIT` 但省略 `duration_ms`，自动补默认定时停留时长 `20000ms`（保证前端渲染头顶徽章并到期触发 `ActionCompleted` 唤醒）。
  - **个性化重要度回写规则（`memory_importance_updates`）**：
    - 为可选数组，单次最多生效 **5 条**；允许更新的 `memory_id` 白名单覆盖本次提示词中展示的全部记忆（含带 `is_new=True` 标记的新触发记忆与 Top-K 召回记忆），提示词引导模型优先为新记忆打分、旧记忆仅在重要度明显偏离时重评；
    - 每条 `importance` 必须为 `1..10` 整数；单条不在白名单、格式非法或分值越界直接静默忽略，**不阻断合法主动作提交**；
    - 通过校验的更新在世界锁外的独立短事务内按 `WHERE run_id = :run_id AND agent_id = :agent_id AND memory_id = :memory_id` 批量回写 `memories.importance`。

---

## 7. 模型网关、25 人并发与前端接口扩展契约（Stage 2 `4B`、Stage 3 `5A`、Stage 4 `5B`）

### 7.1 后端环境变量（仅后端读取，严禁 `VITE_*` 暴露）
| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LLM_ENABLED` | `false` | 全局总开关；本地单测与纯规则运行默认关闭 |
| `LLM_PROVIDER` | `openai_compatible` | 适配器类型（通过 `ProviderAdapter` 隔离供应商差异） |
| `LLM_BASE_URL` | `""` | OpenAI 兼容端点根地址 |
| `LLM_API_KEY` | `""` | `SecretStr`，严禁写入日志 |
| `LLM_MODEL` | `""` | 对话决策模型名称 |
| `LLM_TIMEOUT_SECONDS` | `20.0` | 单次模型请求超时 |
| `LLM_MAX_RETRIES` | `1` | 网络/5xx/429 最大重试次数 |
| `LLM_MAX_CONCURRENCY` | `6` | `cognition` 进程全局并发模型调用信号量上限 |
| `DECISION_JOB_LEASE_SECONDS` | `60` | `DecisionJob` 租约秒数（配置校验须严格大于 `LLM_TIMEOUT_SECONDS * (1 + LLM_MAX_RETRIES)`） |
| `EMBEDDING_ENABLED` | `false` | Embedding 语义相关性总开关；默认关闭自动退化为 `topic_overlap` |
| `EMBEDDING_BASE_URL` | `""` | OpenAI 兼容 `/embeddings` 根地址（可与 `LLM_BASE_URL` 分开配置不同供应商） |
| `EMBEDDING_API_KEY` | `""` | `SecretStr`，严禁写入日志 |
| `EMBEDDING_MODEL` | `""` | Embedding 模型名称（落库 `memories.embedding_model` 用于跨模型切换识别） |
| `EMBEDDING_TIMEOUT_SECONDS` | `5.0` | 单次批量 Embedding 轻量超时（不重试，超时即无感降级 `topic_overlap`） |
| `EMBEDDING_BATCH_MAX_TEXTS` | `16` | 单次检索前惰性补齐的最大新记忆条数上限（不含查询文本） |

### 7.2 25 人并发与数据库性能要求
1. **并发任务执行（`5A`）**：`RuleJobWorker` 必须从串行循环改造为异步在途任务池（受 `asyncio.Semaphore(LLM_MAX_CONCURRENCY)` 限制，单个慢 LLM 请求不阻塞空闲槽位继续认领新任务），保留 `uq_decision_jobs_unfinished_agent` 防止单角色并发双任务，租约取 `DECISION_JOB_LEASE_SECONDS`（默认 60s）。
2. **预算原子预留与孤儿回收**：
   - 按**单次真实上游 HTTP 请求**（含 retry 的每次 `attempt`）在短事务内持 `runs` 锁检查 `model_requests_used + model_requests_reserved < max_model_requests`，成功则 `model_requests_reserved += 1` 并写入 `model_calls(attempt=n, request_status='running')`；
   - 请求结束后（无论成功、超时或异常）在独立短事务内持 `runs` 锁扣减 `model_requests_reserved = max(0, reserved - 1)`、累加 `model_requests_used += 1` 并结算 `model_calls`（`succeeded | timed_out | failed`，保留真实 `latency_ms` 与真实/可空 Token）；
   - 当 `DecisionJob` 租约过期被回收、`RunStopped` 或 `cognition` 启动恢复时，自动将对应残留 `running` 的 `model_calls` 标记为 `cancelled` 并同步扣减 `runs.model_requests_reserved`，防止进程异常退出造成预算永久泄漏。
3. **脏写优化（`5B`）**：`PostgresWorldRepository` 追踪被修改的 `dirty_agent_ids` 与 `dirty_location_ids`，`save()` 仅写回脏行；`advance_time` 仅更新 `action_type == "MOVE"` 的移动中角色位置，避免 25 人每 250ms 全量深拷贝与全表更新拖长排他锁。

### 7.3 只读视图 DTO 扩展（向后兼容旧前端）
- `RunView` 新增可选/默认字段：`map_id: str | None = None`、`simulation_mode: Literal["rule", "hybrid"] = "rule"`、`budget: {used, reserved, max} | None = None`。
- `LocationView` 新增：`sector_id: str | None = None`、`arena_id: str | None = None`、`object_name: str | None = None`、`notes: tuple[LocationNoteView, ...] = ()`。
- `AgentView` / `AgentDetail` 新增：`sprite_key: str = "default"`、`tier: Literal["core", "background"] = "core"`、`arena_id: str | None = None`、`emoji: str | None = None`、`activity_description: str | None = None`、`chatting_with: str | None = None`（按 `active_conversation` 未过期租约或活跃 `TALK` 计算）；放宽 `LastDecisionView.source` 为 `"rule" | "model"`、`action` 为 `"MOVE" | "TALK" | "WAIT" | "JOIN_ACTIVITY"` 并增加可选 `emoji`、`activity_description`、`message`；放宽 `DecisionStatus.source` 为 `"rule" | "model"`、`RuleStatus.mode` 为 `"rule" | "hybrid"`；`MemoryView` 新增向后兼容可选字段 `importance: NonNegativeInt = 0`（透出基线或模型重评后的记忆重要度）。
- **前端渲染硬规则（Phaser 3，已于 Stage 2 落地冻结）**：
  - 位置与时钟纠偏复用 `map-motion.ts` + 框架无关的 `CampusMotionEngine`（`motion-engine.ts`）驱动 `segments` 折线插值，由 Phaser 3 单帧循环同步四向行走动画与 HTML/DOM 叠加层投影（不在 60fps 循环中触发 React 重渲染）；行走方向由当前折线段 `(dx, dy)` 决定；
  - 对话气泡只由权威 `events` 中的 `MessageDelivered` 驱动（开发态 / `?previewBubbles=1` 可启用本地只读预览样本），头顶徽章同时兼容 `emoji` 与纯 `activity_description` 悬停提示；所有动态文本严格按 React 纯文本渲染（防 XSS），支持仿真时钟自动淡出、多气泡防遮挡及低缩放紧凑名牌确定性防遮挡（不篡改外层锚点世界坐标）；
  - `PAUSED` / `FINISHED` / `FAILED` / 断线时必须立刻停止动画帧外推并冻结显示时钟、气泡倒计时与权威角色坐标；行走途中 `PAUSED` 刷新页面时，坐标严格锁定服务端 `agent.position`（零跳变），同时按未完成 `MoveAction` 当前折线段还原四向朝向。
