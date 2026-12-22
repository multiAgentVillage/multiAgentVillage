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

> **状态**：`✅ 已冻结（2026-12-17，分支 feat/stage6-tsinghua-map-ui，关联 Closes #3）`

### 3.1 零迁移、零新枚举与向后兼容边界
- **数据库迁移**：维持 Alembic head 为 `0005_memory_embeddings`，零新增数据库迁移，严禁修改 `0001`–`0005`。
- **事件与命令枚举**：不新增任何 `EventType` 或 `CommandKind`。
- **向后兼容**：完整保留 `campus-grid-v1`（含 `drawCampusFloor` 精细地板与「专注地图」）及既有 `demo8`、`demo8_hybrid`、`town25` 预设；完整保留历史 `schema_version=1/2` 运行的只读查看、运行与 Stage 5 零 LLM 回放兼容。
- **版权与仓库隔离红线**：外置正版素材源目录 `assets_external/` 与编译产物目录 `frontend/public/skins/` 严格写入 `.gitignore`，**严禁提交任何 Hana Caraka 原图或派生像素至公开 GitHub**；`frontend/.dockerignore` 不拦截 `public/skins/`，确保本地开发与演示服 Docker 打包自动启用外置皮肤。严禁向任何 AI 模型输入第三方商业原图。

### 3.2 `tsinghua-grid-v1` 静态格子地图契约
- **基本规格**：
  - `map_id = "tsinghua-grid-v1"`，`version = 1`，`name = "浓缩清华园地图 v1"`；
  - `width_tiles = 84`，`height_tiles = 56`（`2688×1792 px`，3:2 比例），`tile_size_px = 32`，`ms_per_tile = 280`，`tiled_map_url = "/maps/tsinghua-grid-v1/tiled.json"`；
  - 静态外置存储于 `backend/app/assets/maps/tsinghua-grid-v1/manifest.json` 与 `frontend/public/maps/tsinghua-grid-v1/tiled.json`（及开源 `tileset.png` + `landmarks/*.png`），严禁将 `collision_grid` / `arena_grid` 塞入 `runs.config_snapshot` 或 `RunView`。
- **空间格局与垂直中轴不变量**：
  - 约 45% 室内 2.5D 立体剖面建筑（全建筑统一采用 Otterisk 四步房梁体系：`Beam 1.png` 光滑方向受光梁 → `Beam 5.png` 仅 90° 拐角/T 字口突出榫头 → `Column.png` 侧壁落地墙脚板 → `Beam ext.png` 长梁中间轻微破形断开；双格北墙、老馆双层复式夹层与贴合东西墙根并向二楼透视侵入的双侧木楼梯，以及全部 6 栋建筑阶梯破形外廓）+ 55% 室外初秋园林水景（整体绿色基底 + 橘金点缀，道路边缘与草地以 47-tile 泥土锯齿带+碎石自然过渡，大草坪四角倒角与中轴八角小广场破形，荷塘西北 100% 满流道对称动态瀑布，南侧贯穿式早秋银杏大道连贯「照澜园 ↔ 银杏林荫西段 ↔ 二校门 ↔ 银杏林荫东段 ↔ 清华学堂」）；
  - **严格南北垂直中轴（`center_x = 42.0`，偏差 ≤ 1 格）**：南侧 **2.5D 清华二校门**（`10×6`，`x: 37..46, y: 45..50`）↔ 中央 **大草坪 & 告示广场**（`x: 28..54, y: 19..41`，鹅卵石中轴主大道 `x: 40..43` + 中心八角广场）↔ 北侧 **2.5D 清华大礼堂红砖穹顶**（`14×8`，`x: 35..48, y: 0..8` + 阶梯双翼礼堂大厅 `x: 31..52, y: 8..18`，严格 `y=8.0` 零重叠、零底边裁切）共轴排布；
  - **师生宿舍物理隔离（西苑书案至 301 书桌直线距离 68.2 格 > 50 格红线）**：西南角独立教师建筑 **照澜园**（`x: 2..20, y: 42..53`，中央垂花门厅微凸破形，2 间教授套间均内配精简独立洗漱隔间）与东北角单栋学生建筑 **紫荆学生宿舍楼**（`x: 55..81, y: 1..25`）对角分离；全部 39 棵树木通过几何净空校验，绝不飘浮于道路或建筑墙体之上。
- **8 大分区（Sectors）/ 22 个区域（Arenas）/ 54 个语义 `location_id` / 259 个互不重叠可通行物理 `slots`（座位与床位直接落于座椅/沙发/床体之上）**：
  1. `old-library`（双层复式老馆图书馆，NW `x: 2..27, y: 2..18`，5 语义点 / 41 槽）：`old-library-hall`（`old-lib-stacks` 8 槽、`old-lib-desks` 20 槽覆盖全部一二层阅览椅位、`old-lib-reading-corner` 4 槽含绿沙发座）、`old-library-carrel`（`old-lib-carrel-desks` 6 槽、`old-lib-carrel-shelves` 3 槽）。
  2. `auditorium`（清华大礼堂，N-Center `x: 31..52, y: 7..18`，3 语义点 / 20 槽）：`auditorium-hall`（`auditorium-stage` 4 槽、`auditorium-seats` 12 槽覆盖全部观众席座位、`auditorium-hearth` 4 槽含壁炉与绿沙发座）。
  3. `zijing-dorm`（紫荆学生宿舍楼，NE 单栋 `x: 55..81, y: 1..25`，18 语义点 / 61 槽，床位/书桌/洗漱台功能分离且独立房间独立 `arena_id`）：
     - `zijing-dorm-hall`（`dorm-bulletin` 3 槽、`dorm-lobby-lounge` 6 槽含大厅绿沙发座）；
     - `zijing-washroom`（`dorm-washroom-sinks` 4 槽、`dorm-washroom-shower` 4 槽）；
     - `dorm-undergrad-301` / `302` / `303`（纯编号命名，各拆 `beds` 4 槽直接落于 4 张床体 + `desk` 书桌椅位；其中 `dorm-303-beds` 第 4 槽 `(80, 7)` 预留给 Stage 9 玩家化身）；
     - `dorm-grad-201` / `202` / `203`（各自独立 `bed` 床体 1 槽 + `study`/`desk` 书桌与书架 3–4 槽）；
     - `dorm-counselor-101`（`dorm-counselor-101-bed` 床体 1 槽 + `dorm-counselor-101-office` 办公桌/谈心绿沙发/公告板 6 槽）。
  4. `lotus-pond`（荷塘月色 · 水木清华，W `x: 2..27, y: 20..39`，5 语义点 / 26 槽）：`shuimu-lotus-pond`（`lotus-pavilion` 6 槽、`lotus-stone-bridge` 6 槽、`lotus-wood-walkways` 6 槽、`lotus-waterfall-view` 4 槽、`lotus-shore-bench` 4 槽）。
  5. `tsinghua-grounds`（二校门 · 大草坪 · 贯穿银杏大道，Center & South，5 语义点 / 30 槽）：`great-lawn-plaza`（`great-lawn-center` 6 槽、`plaza-notice-board` 4 槽、`plaza-benches` 8 槽优先落于石栏椅位）、`second-gate-ginkgo`（`second-gate-arch` 6 槽、`ginkgo-promenade` 6 槽）。
  6. `zijing-canteen`（紫荆园食堂，E `x: 57..81, y: 28..39`，5 语义点 / 33 槽）：`zijing-dining-hall`（`canteen-counter` 6 槽、`canteen-kitchen` 5 槽、`canteen-dining-tables` 12 槽覆盖圆桌与长桌全部餐椅）、`zijing-coffee-corner`（`canteen-coffee-bar` 4 槽、`canteen-coffee-lounge` 6 槽含绿沙发与侧沙发座）。
  7. `tsinghua-xuetang`（清华学堂，SE `x: 56..81, y: 42..53`，6 语义点 / 29 槽）：`xuetang-classroom`（`xuetang-podium` 3 槽、`xuetang-notice` 2 槽、`xuetang-bookshelf` 2 槽、`xuetang-desks` 12 槽覆盖全部课桌椅）、`xuetang-seminar`（`xuetang-seminar-table` 6 槽、`xuetang-seminar-shelves` 4 槽）。
  8. `zhaolan-courtyard`（照澜园 · 教师宿舍，SW 独立建筑 `x: 2..20, y: 42..53`，7 语义点 / 19 槽）：`zhaolan-hall`（`zhaolan-hall-tea` 3 槽）、`zhaolan-prof-1` / `zhaolan-prof-2`（各自独立 `bed` 床体 1 槽、`study` 书案书架 5 槽、`wash` 独立洗漱台 2 槽）。
- **连通性、软槽位与静态环境信息契约**：
  - 全部 54 个语义点与 259 个物理 `slots` 均须 `collision == 0`、`arena_grid == spot.arena_id`、全局两两互不重叠，且经 4 邻域正交 A\* 100% 连通；床头枕位保持 `collision == 1` 防止 A\* 穿床抄近路，床体/沙发座垫格放开可通行以保证角色直接落位在座位与床位上；
  - `MapSpot` 增加可选字段 `slots: tuple[TileCoord, ...] = ()` 与 `info_text: str | None = None`（旧地图如 `campus-grid-v1` 缺省自动退化为单格 `(spot.tile,)` 原行为）；
  - **后端软槽位分配（零新锁、零新表）**：`CampusWorld` 在现有 `runs` 行排他锁内优先分配无人占据且无人正在 `MOVE` 前往的空闲槽位，全满时软降级至人数最少槽位（绝不因满员拒绝 `MOVE`），同目的地续行保持原槽位、路径与 `plan_version`。格子地图移动中改道且已在新槽位中心时，依次记录 `ActionInterrupted` 与 `AgentArrived`，以便回放还原语义地点。开局共享 `initial_location_id` 时，`PostgresRunCreationStore` 与 `ReplayWorldState.from_config_snapshot` 均调用 `maps.assign_initial_agent_positions` 按 `agent_id` 的 Unicode 码点升序错开分配。前端回放直接读取 `ReplayMetaView.initial_state` 中的权威坐标，保证 Stage 5 有无快照时逐字段等价。
  - **两层环境信息分工**：静态只读 `info_text` 仅做到语义 `location_id` 级（13 处核心信息载体），进入同 `arena_id` 时通过 `DecisionContext.arena_environment_info` 以只读板块 `【当前区域环境概况（只读）】` 展示进 Prompt，严禁写入 `location.state["notes"]` 或 `memories` 表；动态环境便签 100% 复用现有 `location_notes` / `nearby_notes` 且无地点白名单限制，实体可拾取线索留给 Stage 8。

### 3.3 双轨合规皮肤与角色精灵契约
- **开源默认皮肤（公开仓库常驻，零外部版权依赖）**：
  - 地图：`frontend/public/maps/tsinghua-grid-v1/{tiled.json, tileset.png}` + 3 个项目原创 2.5D 3/4 俯视暖色协调清华地标贴图 `frontend/public/maps/tsinghua-grid-v1/landmarks/{second-gate-base, second-gate-lintel, auditorium-dome, lotus-pavilion-base, lotus-pavilion-roof}.png`（统一 2.5D 俯视角度、暖棕炭轮廓与地面投影，双轨皮肤共享）；
  - 角色：`frontend/public/sprites/{default, student-1..student-25}.png`（`96×128`，`3×4` 帧，每帧 `32×32`，行序 `down / left / right / up`）。
- **外置 Hana 皮肤（仅本地/演示服，`.gitignore` 屏蔽 `frontend/public/skins/hana/`）**：
  - 由一键确定性脚本 `scripts/build_hana_skin.py` 从 `assets_external/hana_caraka/` 与验证词典 `scripts/hana_tile_dict.json` 编译输出：
    - `skin.json`（版本 3、地图覆层路径、8 帧水波参数、4 帧 `64×128` 满槽荷塘瀑布参数与精灵表布局元数据）；
    - `maps/tsinghua-grid-v1/{base.png, foreground.png, water-frames.png, waterfall-frames.png}`（`2688×1792` 2.5D 精拼底图/前景、8 帧 `32×32` 荷塘动态水波图集与 4 帧 `64×128` 满流道荷塘瀑布图集，运行暂停/断线/回放暂停时水波与瀑布同帧冻结）；
    - `sprites/{default, student-1..student-25}.png`（`320×160`，原生完整 `8×4` 帧，每帧 `40×40`，`frameRate = 10`，行序 `down / left / right / up`，左向由右向水平镜像补齐，脚底统一基线对齐防裁帽；`student-1`/`student-2` 教授采用非秃头儒雅眼镜西装学者造型与学生明显区分）。
- **自动探测与无感降级**：
  - `frontend/vite.config.ts` 在 dev/build 期检测 `public/skins/hana/skin.json` 是否存在，通过 `define.__HANA_SKIN_MANIFEST__` 静态注入（缺失时为 `null`，浏览器严格 0 个 404 请求与 0 控制台报错；兼容纯 Node 单元测试）；
  - 支持 URL 参数 `?skin=default` 随时强制切换为开源默认皮肤验收；
  - `asset-registry.ts` 暴露统一 `spritePortraitStyle(spec)` 助手，供主工作台角色列表与「专注地图」`CampusDirectory` 按当前生效皮肤动态裁切正面像素头像。

### 3.4 后端清华园全核心模板预设与编辑器联动契约
- **`GET /templates/campus-v3?preset=` 预设清单**：
  - 完整保留既有 `demo8`、`demo8_hybrid`、`town25`（绑定 `campus-grid-v1`）；
  - 新增清华园全核心预设（绑定 `tsinghua-grid-v1`，**全员 `tier = "core"`、0 `background` 角色**，`max_input_tokens_per_call = 8000`）：
    - `tsinghua17_hybrid`（主打，`simulation_mode = "hybrid"`，`max_model_requests = 1200`，共 **17 名全核心 AI 角色**：2 名教授入住照澜园西/东苑单间 + 1 名辅导员入住 101 单间 + 3 名研博生入住 201–203 单间 + 11 名本科生分住 `dorm-301-beds`(4人)/`dorm-302-beds`(4人)/`dorm-303-beds`(3人，开局确定性错开并预留 `(80, 7)` 空床给 Stage 9 玩家化身)）；
    - `tsinghua17`（纯规则，`simulation_mode = "rule"`，同 17 名全核心角色与清华园空间格局，用于零 LLM 验证与离线回放）。
- **前端实验编辑器（`ExperimentEditor.tsx`）**：顶部工具条收束为单行紧凑布局（「新建清华园 17 人混合」主按钮 + 「清华园 17 人纯规则」次按钮 + 「更多地图与预设」下拉 + 「打开已保存实验」下拉），草稿内地图只读展示。
- **大模型 Prompt 排版与字符预算契约（`backend/app/cognition/prompts.py`）**：
  - 不使用两阶段地点折叠，直接全量展示 54 个语义开放地点；
  - 决策 Prompt 严格保持 `【相关记忆（Top-K）】` 位于 `【可前往地点】` 之前（规划 Prompt 保持 `【近期关键记忆】` 位于 `【可前往地点】` 之前），并在 `【当前区域公开环境便签】` 之前按需展示只读板块 `【当前区域环境概况（只读）】`；
  - `tsinghua17` / `tsinghua17_hybrid` 预设配置 `max_input_tokens_per_call = 8000`，按 54 个开放地点、8 条日程、6 名周边角色、6 条便签、4 个活动及 12 条记忆的满载样本验证决策与规划 Prompt 无尾部截断。已保存配置、旧运行及用户手动设置的输入上限保持原值。

### 3.5 前端图层层级规范与多分辨率防遮挡契约
- **Phaser 3 内部 Depth 分段规范（含 Stage 7 / 8 / 9 预留）**：
  - `0..9`：室外动态水波动画层（`depth = 5`）；
  - `10..49`：地图地面/墙体/家具静态层（Hana `base.png = 10`；开源 Tiled `10 / 20 / 30 / 40`）；
  - `50..69`：地标底座与低矮装饰；
  - `70..89`：**预留 Stage 8 地面世界物体渲染带**；
  - `90..99`：地点标记、定位光环与角色选中光环；
  - `100..4999`：按 `100 + worldY` 实时 Y-sort 排序的角色精灵（含未来 Stage 9 玩家化身）与高门廊/亭顶/树冠前景（如二校门上楣实现穿门遮挡、荷塘亭顶实现入亭遮挡）；
  - `5000..5999`：**预留 Stage 7 昼夜天色滤镜与夜晚暖光晕渲染带**（严格位于地图/角色/树冠之上、全部 HTML/DOM 叠加层之下）。
- **CSS `--z-*` 分层令牌规范**：
  - 画布 `.campus-stage-shell` 施加 `isolation: isolate`，内部严格分级：`--z-map-canvas: 0` < `--z-map-labels: 10` < `--z-map-agents: 20` < `--z-map-bubbles: 30` < `--z-map-tooltip: 40` < `--z-map-mask: 50`；
  - 页面级「专注地图」遮罩统一降至 `--z-focus-atlas: 900`（严格低于 Ant Design 默认 `Drawer/Modal = 1000`、`Select = 1050`、`Tooltip = 1070`）；
  - 角色活动悬停提示提升至 `--z-map-tooltip` 层，且角色贴近画布顶边（`screenY < 96`）时自动下翻防截断；头顶 Emoji / 叠人徽章偏移按皮肤帧高（`40px` vs `32px`）自适应防遮脸；窄画布对话气泡最大宽度按 `min(228px, 44%)` 与 `bubble-layout.ts` 同步估算。
- **多分辨率验收口径**：在 Chromium `1280×720`、`1440×900`、宽屏展开与「专注地图」四种视口下均无 UI 遮挡、无意外横向滚动条、工具栏 Tooltip 可正常弹出、名牌与气泡零重叠、0 控制台报错、0 HTTP ≥ 400。

---

### 3.6 Stage 6.1 家具落点与通行（已批准）

本节更新 §3.2–3.3 中的清华园家具规则。沿用 `tsinghua-grid-v1`、54 地点、259 槽和 303 第四床 (80,7)。允许小范围调整槽位、代表坐标和家具占地。已有运行和快照不改写，不为旧布局增加地图副本或投影分支。旧运行无快照重建、旧路径与新图的视觉一致性不保证。新运行仍须满足 §2.5。

- 静态 manifest 和 `GET /maps/{map_id}` 的 `spots[].slots[]` 在 x/y 外可带 `kind` 和 `facing`（up/down/left/right）。18 bed、76 chair、12 auditorium_seat、11 sofa、12 bench 仅可作为移动起终点。其余 90 standing、40 free 及无元数据旧格可正常通行。家具使用位 collision 仍为 0，床头为 1。在普通可通行网络中每个使用位必须有出入口。改道保持插值连续，禁止通过原目的家具抄近路。软分配、开局排序、满员降级不变。
- 实时和回放共用行走、对话、家具、原有方向的优先顺序。仅在对应语义地点的静止格心使用家具朝向。保留角色锚点、缩放、遮挡和光环，不对人物施加局部位移。元数据不写入配置快照、运行视图或事件。
- Hana 为本专项视觉基准。按 Alpha ≥128 的静止人物轮廓，床垫对齐身体中心，坐垫对齐下半身中心。目标每轴 2–4 世界像素，普通椅横向上限 3，其余上限 5。公开默认皮肤保持可降级。商业素材及像素检查限授权本地环境，禁止把原图或派生画面输入模型。

---

## 4. Stage 7 与 Stage 7.1 分阶段规划（Issue `#4`）

> 仅冻结 Stage 7 Phase 1。Phase 2 须在本批独立验收后由新窗口单独追问、规划、批准，Stage 7.1 随后独立实施。第 1 章不变量持续有效。
<a id="stage7"></a>

### 4.1 Stage 7 后端

#### 4.1.1 Phase 1 校园时间与真实作息（A+B 已冻结，待验收）

- v3 可选 `campus_clock` 固化在运行配置，默认新清华园两个 17 人预设启用。无此配置延续旧运行语义，不以地图推断，不回写快照。仅从 `runs.sim_time_ms` 推导无时区日历，`start_at=2026-09-07T06:00`、整数 `time_multiplier=60`（1–120）建实验可改，运行不可改。仿真毫秒乘倍率，截止与时长反算向上取整。午夜换日，04:00 换规划周期。Scheduler 与 sim_speed 保持 1，无跳夜、无报时广播。
- 运行级 ms_per_tile=160，含改道。TALK 1500 仿真毫秒、4 轮、160 字、25 仿真秒回复宽限，气泡 4.5 秒，相遇冷却 50 仿真秒。HTTP 20 现实秒，可重试一次，任务租约 60 秒每 20 秒核权续租。混合整个 Run 2000 请求，规则 0，输入 8000，独立规划输出 2048、主决策 768，服从更低的用户上限。
- 17 人在各自床铺清醒开始，303 第四床保留，初始日程默认空，接受显式安排。住所和习惯写在人设。四项一次性活动按首日讲座 09:00–10:30、研讨 14:00–15:30、茶话会 16:00–17:00、诗会 19:00–20:30，默认起点已过则移至下一日，显式编辑不自动改期。展示真实日期、剩余、地点、八区域估算和目的地 ETA。保留原身份和地点语义。
- 清醒空闲且无对话锁，周期首个正常决策日规划，今日无未来安排可补充，无夜间硬截止。每人每周期合计 4 次独立请求，成功含空规划冷却 120 校园分钟，失败 30，跨周期首次不受旧冷却影响。预留事务记录任务、周期和调用，失败计数，未发出不计。独立规划 0–20，主决策可即时增改取消 10 条，最多待办 64，展示 16。已有优先，再优先级、时间、稳定标识。允许冲突和迟到，无提前提醒。at / after_minutes 从上下文评估，任意合法未来，非法逐项忽略，提交时已到点按到期。until 绝对截止，duration_minutes 从动作开始算，二者互斥，完整日期 ISO 分钟，正整数分钟。
- 定时动作至多 24 校园小时，WAIT 默认 30 分钟，JOIN 不越活动截止。continue_current 绑定有效 WAIT 或 JOIN，保留身份、期限、完成版本并可调整日程。WAIT 分类 sleep/rest/meal/wash/study/work/leisure/other。仅 sleep 睡着，须显式合法时长或截止，无效回退。可任意地点睡眠，无单独午睡、数值生理或生活冷却。自然 CompleteAction 醒来，保留错过日程。外界通知、感知、搭话完全隔离，不补收。权威事件区分原始寻址与实际感知名单，允许后者为空。入睡后阻断在途旧提案。
- AgentArrived、ActionCompleted、ActionInterrupted 记录真实动作经历，含时间、位置、类型、描述、原因。按来源幂等补偿，下一次认知读取前补齐。移动 2，休闲/洗漱/休息/其他/对话生命周期 3，进餐学习工作 4，睡眠参与活动 5，私聊正文维持 7 不复制。200 候选，最近 4 经历加评分 8，触发优先去重，半衰期 24 校园小时，权重 0.40/0.35/0.25。
- 临时故障维持动作、执行到期日程或等 10 分钟。每人连续 3 次主决策失败进入基础作息，每 60 校园分钟最多一次正常主决策探测，成功恢复。纯规则、关闭或预算耗尽直接保障，不探测。按 seed 和角色稳定偏移 0–20 分钟，06:00 洗漱、06:30 早餐、07:30 学习工作、11:30 午餐、12:30 休息、13:30 学习工作、17:30 晚餐、18:30 休闲、21:30 洗漱返寝、22:30 睡至次日 06:00。优先有效到期安排，世界复核规则意图、路径和截止。
- 合并唤醒原因，到期动作先完成，沿用唯一未完成任务及原子预算。已有 JSON、事件和消费凭据承载增量，零迁移、零新增枚举。新模式 DecisionRecorded 等事件携带真实日程增量，后端与 TS 投影同步，联合时间和序号取交集。旧记录保留第 2 章语义。实时与回放提供时钟、当前时间、睡眠与预计醒来字段，前端限配置、时间显示与投影兼容。
- 独立验收覆盖倍率、暂停重启、两日 17 人 60×/120×、多源并发、PG/Redis 幂等与补偿、预算降级、旧版本、有无快照与零模型回放。真实收费模型须单独授权，多次自主观察与确定性规则分开报告。

##### 首轮实盘后的生活认知修订（Phase 1 已冻结）

- v3 可选 `meal_hours` 随实验写入运行快照。清华园新预设提供 breakfast 06:30–09:00、lunch 11:00–13:30、dinner 17:00–19:30。每项为两个严格 HH:mm 字符串，同日开始早于结束，每天按校园时间重复，含开始不含结束。已开启校园时钟的清华园旧配置缺省时只读采用本版默认值，无时钟保持旧模式，其他地图不注入清华园设施。不改写已有快照。
- 规划与主决策均客观呈现个人习惯和日常生活需要。依次展示当前时空、身份、当前位置、当前状态、对话、日程、校园生活服务、校园活动、周围环境、规划区域矩阵、按 sector 分组的可达地点和相关记忆。服务展示供餐状态、打餐台、餐桌、个人住所与洗漱设施，核对真实地图和开放状态。供餐不占用 Activity，不改变开闭、规则作息、唤醒、模型请求条件或行为合法性。不强制三餐，不限制重复进餐。
- 明确 WAIT 保持原地，跨地点先 MOVE，sleep 包含午睡和夜间入睡，rest 保持清醒。无新增生活事实状态。保留记忆检索与 8000 输入预算，字符估算下优先保护当前时空、身份、动作、对话和触发、日程、生活服务及近期经历，按完整条目裁剪。保留首次实盘证据，以相同预设、seed、模型与四项活动进行一次全日对照，单次结果仅判断趋势。

#### 4.1.2 Phase 2 活动真实性与群体知识传播（C+D 未冻结）

**C. 公共活动的身份、地点与开讲条件**

- 候选配置为可选的 `host_agent_ids` 和 `participant_location_id`。保留同一场活动的 `activity_id`，在构建角色上下文时按身份映射地点 ID、名称与区域。以大礼堂为例，教授看到 `auditorium-stage`，听众看到 `auditorium-seats`。两套 Prompt 共用映射，具体落点仍由现有软槽位分配器决定。普通移动保留自由选址。
- 区分计划时间和现场事实。到场、再次决策及提交动作时均考虑当前时间、主持状态、参与地点和动作冲突。允许主持人到点先行开讲。需要主持的讲座在主持人缺席时提示“等待主讲人”，听众可自主等待、交谈或离开。正式参与由 `CampusWorld` 在提交时复核。引导 `WAIT` 的自由描述符合现场事实，分别验收文字表现和权威动作。
- **待拍板**：主持人数与交接、自由活动和旧配置的默认语义、听众精确到地点还是允许站立旁听、提前到场与结束边界、主持人中断或返回、过期提案如何安全重评。明确结束和中断对仍在参与者的影响。

**D. 区域感知、有限次续讲与记忆**

| 场景 | 规划中的信息范围 | 决策与记忆 |
| --- | --- | --- |
| 首次实际开讲 | 同一 `arena_id` 的在场角色，含尚未加入的听众，覆盖后排，独立于普通视距和最近邻截断 | 传播开场信息。区域内角色各有一次重新决策机会，遵守睡眠、对话锁、在途任务及预算限制。避免重复唤醒刚发言的主持人。无需等待名单或专用 WAIT 登记。 |
| 主持人续讲 | 发言当时正在同场活动中实际参与的听众，另保留主持人自己的发言记录 | 逐段写入记忆，不因每段发言再唤醒全场或所有听众。普通一对一 `TALK` 维持原有收件范围。 |
| 正常结束或中断 | 受影响的实际参与者 | 提供状态变化信息与重新决策机会。具体记忆、清理和恢复规则待确认。 |

- 以现有 `wake_due()` 为扩展起点。主持人首次 `JOIN_ACTIVITY` 后保持参与，有限次中途唤醒。正常续讲不退出重入、不重复开场、不重置整场结束时间。考虑复用 `JOIN_ACTIVITY.message` 表达公开发言，`activity_description` 只描述行为。向主持人提供必要的近期讲授上下文。
- 世界层在发言提交时确定收件人，与发言内容、发言者和活动标识一起写入权威事件及 outbox。现有 `participants` 是累计名单，不能直接代表现场听众。禁止按 Worker 消费时的在场情况倒推收件人。认知层沿用事件来源、幂等写入和补偿消费。记忆保留“谁说了什么”的归属，公开陈述不能替代权威物证。
- **待拍板**：发言次数、间隔、时长和近期上下文长度，首次开场与恢复是否再次广播，日程、起床和续讲同时到期时的合并与优先级。处理模型超时、过期提案、重复消费、暂停恢复和规则降级，避免漏唤醒、重复开讲及预算耗尽后空转。确认记忆重要度、开场和结束的写入范围、信息写入与决策读取的先后关系。

**阶段交付与拟验收**

- Stage 7 提供实时与回放可读取或确定性推导的时钟参数、作息、活动状态、公开发言和记忆时间边界。前端仅做必要的类型、读取及 TypeScript 回放投影兼容。昼夜滤镜、光源和交互界面留给 Stage 7.1。
- 优先评估复用 JSONB、现有四类动作和事件载荷。事件如何区分首次加入与续讲、如何在不重启动作的情况下回放发言、是否涉及枚举或迁移，均须在规划时论证。若影响 Stage 8 预留的 `0006_world_objects`，先说明冲突再拍板。保留旧运行和快照。
- 用可重复场景验证跨日与暂停恢复、夜间路过免打扰、教授迟到、到点开讲、有限次续讲及途中离场。让一名学生在两段发言之间离开，另一名学生此时加入，验证各自只收到应听到的段落。覆盖消费延迟、重复投递、私聊隔离、预算降级、有无快照及前后端零 LLM 回放，按事件序号检查无未来记忆。
- 另以 17 人完整校园日观察作息差异、活动选择与模型成本。将可严格断言的世界规则与需多次观察的自主行为分开报告。实盘次数、预算和量化门槛待确认。

<a id="stage71"></a>

### 4.2 Stage 7.1 前端 · 昼夜视觉与时间交互（未冻结）

- 复用 Stage 7 的权威数据与映射。展示校园日期、时刻与倍率、角色睡眠及日程、活动状态与公开发言。实时与回放使用各自的显示时钟，暂停、终态或断线时立即冻结，刷新和跳转后按目标时刻复原。
- 复用第 3.5 节为原 Stage 7 预留的 Phaser `5000..5999` 深度区间，呈现黎明、白昼、黄昏、夜晚的平滑变化和室内外局部灯光。光影位于地图、角色与树冠之上，HTML 名牌和气泡之下。模型文本保持纯文本渲染。
- **待拍板**：时间展示与可操作范围、天色关键帧、灯光位置与强度、夜间可读性、睡眠和公开发言的呈现方式、旧地图降级、性能与视觉验收阈值。保留授权素材隔离与默认皮肤回退。
- **拟验收**：在默认与授权 Hana 皮肤下核对全天过渡、夜间可读性、刷新零跳变、断线冻结及 Stage 5 倍速与拖拽回放。覆盖 1280×720、1440×900、宽屏与专注地图，分别检查清华园 17 人及旧地图 25 人兼容与性能。

---

## 5. Stage 8 详细契约（世界物体系统与用户高自由度动态投放 · Issue `#5`）

> **状态**：`⏳ 待 Stage 8 开工前通过 /grill-me → /plan 冻结`

本阶段开工前需冻结的契约要点：
- `0006_world_objects` 数据库表结构、约束与索引；
- 新命令/动作契约（用户投放/移除物体、角色 `PICK_UP` / `PLACE` 与禁销毁校验）及新事件（`ObjectPlaced`、`ObjectObserved`、`ObjectMoved` 等）；
- `RunView` / 回放投影中的物体视图字段与前端地图物体渲染/投放交互规范。

---

## 6. Stage 9 详细契约（玩家角色第一人称扮演与人机深度互动 · Issue `#6`）

> **独立分支实现草案，团队评审与正式验收待完成**

- v3 实验可追加一名无自动日程的玩家，总人数上限仍为 50。原实验默认旁观，旧快照保持可读。
- POST /runs/{run_id}/player-actions 接收带轮次、计划版本和采样时间的单一动作意图。服务端绑定唯一玩家，沿用 ProposeAction、世界锁、事件和回放。此版本限可信工作台单人使用。
- MOVE 由权威地图寻路。落在地点槽位时关联地点，其他格子的 location_id 为空。对话期间含玩家的回复租约为 75 秒模拟时间，告别在发言完成后解锁。无模型时也可搭话。
- 玩家在脚下创建物体或放下持有物，拾取沿用 Stage 8 的可见性、可达性和版本检查。回放、暂停、离线及终态禁用输入。

原计划要点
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
