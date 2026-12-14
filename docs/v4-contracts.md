# 校园涌现：v4 演进技术契约（Stage 5 → Stage 10）

> **本文档承接已完全冻结的 [v3 冻结技术契约](v3-contracts.md)，与 [当前开发路线图](current-roadmap.md) 共同构成 v4 开发的唯一权威契约。**
> **管理原则（分层滚动冻结）**：第 1 章的跨阶段全局不变量在 Stage 5 开工前即冻结生效；第 2–7 章的各阶段详细接口与数据结构契约，在进入对应阶段施工前通过 `/grill-me` → `/plan` 逐章冻结，避免过度提前写死或边写代码边破坏跨阶段边界。

---

## 1. v4 全局不变量与跨阶段咬合边界（已冻结）

以下 6 条约束适用于全部 `Stage 5 → Stage 10`，任何单阶段施工均不得违反：

1. **向后兼容与配置版本策略**
   - `tsinghua-grid-v1` 新地图及 v4 可选能力（24h 现实时间映射、玩家化身配置、悬疑剧本预设等）优先作为 `schema_version=3` 的向后兼容可选字段扩展，非必要不硬升 `schema_version=4`。
   - 完整保留 `schema_version=1`、`schema_version=2` 与旧 `campus-grid-v1` 历史运行的读取、回放与运行兼容，严禁改写已有历史快照。
2. **增量迁移红线**
   - 严禁修改已发布的 `0001_baseline.py` 至 `0005_memory_embeddings.py`。
   - v4 凡涉及新表、新列或 CHECK 约束变更，统一从 `0006_*` 起严格增量迁移，并经 `alembic upgrade head && alembic check` 校验零差异。
3. **零 LLM 回放的可扩展投影边界（Stage 5 ↔ Stage 7/8/9/10）**
   - `ReplayService` 必须为纯只读消费（零世界写锁、零 LLM/Embedding 调用），基于已提交的 `events` 流水与 `snapshots` 表还原任意时刻视图。
   - 回放状态还原采用按事件类型解耦的可扩展投影器（Reducer），确保后续新增的昼夜视图、世界物体事件、玩家行动与指认定罪事件无需重写回放引擎即可无缝兼容。
4. **大地图外置、房间隔离与美术合规边界（Stage 6 ↔ Stage 7/8/10）**
   - 新地图 `tsinghua-grid-v1` 的瓦片网格、碰撞矩阵与区域矩阵继续通过 `map_id` 从静态资产只读加载，严禁塞入 `runs.config_snapshot` 或高频轮询的 `RunView`。
   - `tsinghua-grid-v1` 宿舍区须提供具备独立 `arena_id` 的带门独立房间/隔间，作为睡眠作息与房间局部物体可见性的空间锚点。
   - 新增可爱像素角色与地图素材须严格合规（原创或明确允许公开仓库分发的开源 CC0/MIT 素材），并同步登记至 [THIRD_PARTY_ASSETS.md](THIRD_PARTY_ASSETS.md)；禁止引入第三方商业像素素材（CuteRPG / LimeZu / Pipoya）。
5. **权威时钟与 24 小时映射分离边界（Stage 7 ↔ 全局）**
   - `runs.sim_time_ms` 保持为底层唯一权威单调毫秒时钟；现实 24 小时时刻与 Phaser 3 昼夜天色光影均为基于 `sim_time_ms` 与 `config_snapshot` 时钟参数的纯确定性映射，确保 A\* 移动插值、`PAUSED` 同帧冻结与回放倍速同步零破坏。
   - 全员时间感知通过只读时钟上下文注入 Prompt 实现，**严禁通过高频全员报时广播事件唤醒 LLM 消耗预算**；角色睡眠状态须具备路过视野免打扰护栏。
6. **世界物体、玩家化身与强推理的权威管道边界（Stage 8 / Stage 9 / Stage 10）**
   - **世界物体（Stage 8）**：所有物体创建、拾取、放置均经 `CommandProcessor → CampusWorld → UnitOfWork`（持 `runs` 行排他锁）原子提交并产出事件；物体区分“公开可见”与“仅同房间 `arena_id` 可见”；**领域层硬编码禁止角色销毁世界物体**。
   - **玩家化身（Stage 9）**：用户操控角色直接复用现有 `AgentState`（`tier="player"`、`source="human"`）与 `ProposeAction` 权威管道，不另建平行世界实体表；`RuleJobWorker` 跳过玩家角色不抢占控制权；含玩家参与的对话适当放宽回合间超时租约。
   - **强推理与定罪防幻觉（Stage 10）**：核心角色升级为有界多轮 `messages[]` 对话线程 + 反思式定时 `/compact` 压缩（规则回退时须同步补写线程防认知断层）；悬疑剧本中的 `ACCUSE` 定罪动作必须经 `CampusWorld` 校验发起者已真实触发 `ObjectObserved` 并持有权威 `object_id` 物证，严禁大模型凭空编造假证。

---

## 2. Stage 5 详细契约（存档管理与零 LLM 全过程回放 · Issue `#2`）

> **状态**：`✅ 已冻结（2026-12-14，分支 feat/stage5-archive-replay，关联 Closes #2）`

### 2.1 零迁移、零新枚举与向后兼容边界
- **数据库迁移**：维持 Alembic head 为 `0005_memory_embeddings`，零新增数据库迁移，严禁修改 `0001`–`0005`。
- **事件与命令枚举**：不新增任何 `EventType` 或 `CommandKind`。
- **地点便签可选载荷扩展**：`WAIT`（含定时与无 `duration_ms` 的即时等待）与 `JOIN_ACTIVITY` 在写入 `location_note` 时，向 `DecisionRecorded.payload` 追加向后兼容可选键 `"location_note": str`、`"location_note_id": str`（与 `LocationRuntime.append_note` 生成的权威 `note_id` 严格一致）、`"location_note_location_id": str`，并同步在定时 `ActionStarted.payload` 附带 `"location_note"` 与 `"location_note_id"`；回放投影器优先按 `location_note_id` 幂等去重还原，历史旧事件缺少 `location_note_id` 时回退 `replay-note-<event_id>`、缺少 `location_note` 时静默忽略。
- **全版本回放兼容**：完整兼容存量 `schema_version=1`（W1 5 地点通知）、`schema_version=2`（W2 5 地点 + 6 条双向折线）与 `schema_version=3`（格子地图）历史运行的只读回放与存档管理，且在 `snapshots` 表为 0 行时可由 `config_snapshot`（`seq=0`）完整折叠还原。

### 2.2 历史仿真存档列表与筛选契约（`GET /runs`）
- **`RunSummary` 向后兼容扩展字段**（全部新增字段设默认值，同时兼容 `RunView` 与 `POST /runs`）：
  ```json
  {
    "run_id": "run-...",
    "experiment_id": "exp-...",
    "name": "校园多智能体小镇",
    "status": "FINISHED",
    "sim_time_ms": 660500,
    "last_seq": 3093,
    "schema_version": 3,
    "map_id": "campus-grid-v1",
    "simulation_mode": "hybrid",
    "agent_count": 25,
    "model_requests_used": 501,
    "max_model_requests": 1100,
    "created_at": "2026-12-14T10:00:00Z",
    "updated_at": "2026-12-14T10:11:01Z"
  }
  ```
- **查询参数与响应**：
  - `GET /runs` 支持可选查询参数：`status: RunStatus | None`、`simulation_mode: Literal["rule", "hybrid"] | None`、`map_id: str | None`、`q: str | None`（按名称或 `run_id` 不区分大小写模糊匹配）、`limit: int = 50`（`1..200`）、`offset: int = 0`（`>= 0`）。
  - 按 `created_at DESC, run_id ASC` 排序，返回 `RunList = {items: RunSummary[], total: int}`。

### 2.3 安全删除与消费者防毒丸契约（`DELETE /runs/{run_id}`）
- **状态守卫与响应码**：
  - 允许删除全部非 `RUNNING` 运行（`DRAFT | READY | PAUSED | FINISHED | FAILED`）；
  - `status == "RUNNING"` 时严禁删除，返回 `409 Conflict`；
  - `run_id` 不存在时返回 `404 Not Found`；
  - 删除成功返回 `200 OK` 与 `DeleteRunResult = {"deleted": true, "run_id": "..."}`。
- **事务级联清理范围**：
  - 在单个数据库事务内对 `runs` 行施加排他锁（`SELECT ... FOR UPDATE`），核验状态后按外键依赖顺序级联删除全部 11 张运行子表（`model_calls → decision_jobs → memories → outbox → consumer_receipts → commands → events → snapshots → agent_states → activities → location_states`）与 `runs` 行本身；
  - **严禁删除或修改关联的 `experiments` 与 `agent_profiles` 模板数据**。
  - 删除提交后，API 层调用 `ConnectionManager.close_run(run_id)` 关闭仍挂载该运行的 WebSocket 连接。
- **消费者防毒丸规则**：
  - `display`（`RealtimeObserver`）与 `cognition`（`PostgresObservationStore`、`PostgresRuleJobStore`）在消费 Redis Streams 消息时，若发现 `EventRecord` 缺失且对应 `Run` 行也已不存在（已被安全删除），须记录日志并安全跳过返回，使 `RedisStreamTransport` 正常执行 `XACK` 避免永久 `pending`；若 `Run` 仍存在而事件缺失或内容不一致，仍须抛出 `ValueError` 拒绝伪造事件。

### 2.4 `WorldMemento` 与自动定期快照契约（`snapshots` 表）
- **配置项**：新增后端环境变量 `SNAPSHOT_EVENT_INTERVAL`（默认 `500`，范围 `0..100000`，`0` 表示关闭自动写快照；空字符串按默认值处理；透传至 Docker Compose `x-backend-environment`）。
- **写入时机**：仅在 `CommandProcessor` 既有的世界提交事务内（持有 `runs` 锁、完成 `events` 落库后、事务 `commit` 前），当 `uow.snapshots is not None` 且 `SNAPSHOT_EVENT_INTERVAL > 0` 且本批产生事件包含 `RunStopped` 或跨越 `prev_seq // interval < world.last_seq // interval` 时，调用 `world.create_memento()` 以 `ON CONFLICT (run_id, seq, sim_time_ms) DO NOTHING` 幂等写入 `snapshots`。
- **快照载荷格式（`schema_version=1`）**：
  - `WorldMemento._opaque_state_json` 采用规范化 JSON（`sort_keys=True, separators=(",", ":"), ensure_ascii=False`）配 SHA-256 `state_hash`，序列化 `run_id`、`status`、`sim_time_ms`、`run_epoch`、`last_seq`、`recovery_reason`、`has_started`、`agents`、`locations`、`activities`（不冗余复制 `config_snapshot`）。
  - `CampusWorld.from_memento(memento, read_only=True)` 构造只读世界实例，拒绝任何写命令。

### 2.5 纯只读 `ReplayService`、可扩展事件投影器与只读回放接口
- **领域层可扩展投影器（`backend/app/domain/replay_projector.py`）**：
  - 严守领域层零外部依赖红线；按 `EventType` 注册解耦的投影处理函数（`ReplayProjectorRegistry`），支持 `ConfigValidated`、`RunStarted`、`RunPaused`、`RunResumed`、`RunStopped`、`DecisionRecorded`、`ActionStarted`、`AgentArrived`、`ActionCompleted`、`ActionInterrupted`、`MessageDelivered`、`NoticePublished`、`AgentObserved`、`LocationClosed`、`ActivityTimeChanged`；
  - 对未知未来事件类型（Stage 7–10 新增事件前/回退场景）安全透传，仅推进 `last_seq` 与 `sim_time_ms` 绝不崩溃；
  - `ReplayWorldState.from_config_snapshot` 与 `from_memento` 统一构建状态，结合 `action_position()` 在任意 `sim_time_ms` 下给出确定性插值坐标。
- **纯只读 `ReplayService` 约束**：
  - 全程零 `FOR UPDATE` 写锁、零数据库写入、零 LLM/Embedding 调用；
  - 保留既有领域只读协议 `ReadOnlyView`（`run_id, seq, sim_time_ms, snapshot`）及 `ReplayService.state_at(run_id, seq) -> ReadOnlyView`；
  - 优先加载 `seq <= target_seq` 的最近 `snapshots` 加速还原，无快照时自动从 `config_snapshot`（`seq=0`）完整折叠；
  - **动态日程在有快照 vs 无快照回放中的行为边界**：Stage 3.5 遵循零新事件契约，未将运行期 `agent.plan["dynamic_schedule"]` 的每次实时增删改落入 `events` 表，而 `WorldMemento` 完整持久化了检查点时刻的 `agent.plan`。因此，Stage 5 回放承诺**全部可见世界与交互状态**（`status`、`locations` 含 `notes[*].note_id`、`activities`、各角色的 `position` / `location_id` / `action` / `emoji` / `activity_description` / `chatting_with` / `last_decision`、对话气泡及截至 `at_seq` 的 `memories`）在有快照与无快照回放间严格逐字段等价；而 `AgentView.current_goal` 与 `AgentDetail.schedule` 属于「参考日程」——命中 `snapshots` 时反映最近快照中的 `dynamic_schedule`（并扣除其后已完成的 `schedule_id`），无快照纯事件回放时回退为 `config_snapshot` 初始日程（扣除已完成 `schedule_id`）。
- **新增 4 个纯只读 HTTP 回放接口**：
  1. `GET /runs/{run_id}/replay/meta` → `ReplayMetaView`：返回 `{run_id, experiment_id, name, status, schema_version, map_id, simulation_mode, duration_ms, total_seq, event_count, is_live_running, snapshot_cursors: [{seq, sim_time_ms}], initial_state: RunView}`（其中 `initial_state` 为 `seq=0, sim_time_ms=0` 初始状态，`duration_ms` / `total_seq` 作为本次回放会话的截断上限）。
  2. `GET /runs/{run_id}/replay/state?seq=&sim_time_ms=` → `ReplayStateView`：返回 `{run_id, seq, sim_time_ms, snapshot_seq_used, state: RunView}`；支持按 `seq`、按 `sim_time_ms` 或两者联合查询（缺省还原至终态）。
  3. `GET /runs/{run_id}/replay/events?after_seq=0&limit=1000&to_seq=` → `EventPage`：回放专用只读大分页（`limit` 范围 `1..1000`，`to_seq` 用于截断 `RUNNING` 回放区间），不改动实时 `GET /runs/{run_id}/events` 的 `limit <= 200` 冻结契约。
  4. `GET /runs/{run_id}/replay/agents/{agent_id}?at_seq=&sim_time_ms=` → `AgentDetail`：返回投影时刻的角色详情与按 `EventRecord.seq <= at_seq` 严格过滤的防剧透历史记忆及参考日程。

### 2.6 前端存档管理与 Phaser 3 零 LLM 回放播放器契约
- **交互入口**：
  - 顶部运行选择器旁提供「历史存档管理」宽抽屉（支持状态/模式/地图筛选、关键词搜索、元信息表格与「实时 / 回放 / 删除」操作；`RUNNING` 禁用删除并提示原因，`PAUSED` 删除二次确认弹窗给出额外提醒），浏览存档不卸载 Phaser 画布。
  - 工作台概览卡顶部提供「实时监控 / 零 LLM 回放」分段切换器；支持 `PAUSED / FINISHED / FAILED` 以及 `RUNNING`（截断截至进入瞬间已提交历史并给出信息条提示）进入回放；进入回放即刻断开 WebSocket 与实时状态/指标/事件轮询。
- **混合预取与确定性播放**：
  - 前端同构实现按事件类型可扩展的 TypeScript 投影器，按 `1000` 条/页渐进加载回放事件并每 `250` 条建立内存关键帧实现 0ms 进度条拖拽；总事件超过 `20,000` 条或拖拽命中未加载区间时自动回退调用后端 `GET /runs/{run_id}/replay/state`。
  - 复用 `CampusMap` / `PhaserCampusStage` / `CampusPhaserScene` 与 HTML/DOM 气泡及头顶徽章叠加层，以精确虚拟时钟驱动 `movePose`（绕过实时 `1.15x` 追赶平滑），支持播放/暂停、重头播放、`±5s` 步进、`0.5x / 1x / 2x / 4x / 8x` 倍速（行走动画帧率平滑钳位在 `0.5x..3x`）、进度条实时拖拽、点击回放时间线任意事件跳点与非输入焦点空格播放/暂停；所有文本一律按 React 纯文本渲染防 XSS。

---

## 3. Stage 6 详细契约（清华园地图、可爱像素角色与前端遮挡治理 · Issue `#3`）

> **状态**：`⏳ 待 Stage 6 开工前通过 /grill-me → /plan 冻结`

本阶段开工前需冻结的契约要点：
- `tsinghua-grid-v1` 地图尺寸、核心地标命名、宿舍独立房间 `arena_id` 与交互点清单；
- 新像素角色精灵尺寸、四向帧布局、`asset-registry.ts` 注册契约与素材许可台账；
- 前端工作台与地图叠加层的图层 `z-index` 层级规范及多分辨率（1280 / 1440 / 宽屏）防遮挡验收标准。

---

## 4. Stage 7 详细契约（24 小时现实时间、昼夜天色与人类真实作息 · Issue `#4`）

> **状态**：`⏳ 待 Stage 7 开工前通过 /grill-me → /plan 冻结`

本阶段开工前需冻结的契约要点：
- `config_snapshot` 中 24h 时钟参数（起始分钟、时间流速倍率及向后兼容默认值）与格式化规范；
- Phaser 3 昼夜滤镜关键帧与夜晚局部灯光渲染契约（位于地图/精灵之上、HTML 气泡/名牌之下）；
- `agent.state` 轻量作息字段、`is_sleeping` 视野免打扰与高优先级唤醒白名单、以及 24h 节律日程规划 Prompt 约定。

---

## 5. Stage 8 详细契约（世界物体系统与用户高自由度动态投放 · Issue `#5`）

> **状态**：`⏳ 待 Stage 8 开工前通过 /grill-me → /plan 冻结`

本阶段开工前需冻结的契约要点：
- `0006_world_objects` 数据库表结构、约束与索引；
- 新命令/动作契约（用户投放/移除物体、角色 `PICK_UP` / `PLACE` 与禁销毁校验）及新事件（`ObjectPlaced`、`ObjectObserved`、`ObjectMoved` 等）；
- `RunView` / 回放投影中的物体视图字段与前端地图物体渲染/投放交互规范。

---

## 6. Stage 9 详细契约（玩家角色第一人称扮演与人机深度互动 · Issue `#6`）

> **状态**：`⏳ 待 Stage 9 开工前通过 /grill-me → /plan 冻结`

本阶段开工前需冻结的契约要点：
- `tier="player"`、`source="human"` 与 `MOVE` 可选 `target_tile: [x, y]` 的契约扩展；
- 含玩家对话的超时租约时长、主动结束对话语义与 `RuleJobWorker` 跳过/记忆保留规则；
- 前端玩家扮演视角（点地板寻路、AI 搭话实时回复输入栏、周边拿放物体）的状态同步与防 XSS 规则。

---

## 7. Stage 10 详细契约（多轮反思上下文与“寻找凶手 / 栽赃”互动剧本 · Issue `#7`）

> **状态**：`⏳ 待 Stage 10 开工前通过 /grill-me → /plan 冻结`

本阶段开工前需冻结的契约要点：
- 核心角色多轮 `messages[]` 对话线程持久化结构（及增量迁移方案）、反思式 `/compact` 触发阈值、输出结构与预算扣减策略；
- 角色私密目标/私密初始记忆隔离边界（严禁泄露至其他角色上下文或公开视图）；
- `ACCUSE` 指认/定罪动作的权威物证校验规则、`tsinghua_mystery` 剧本预设配置与用户栽赃/探案双模式验收口径。
