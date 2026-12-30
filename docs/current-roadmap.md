# 校园涌现：当前开发路线图（v3 / v4 演进真源）

**v4.1 课程交付**　[公网工作台](https://62.234.148.122:8080/)已通过访客回放、管理员和助教登录验证。交付包含 Stage 8、9 和 10A，Stage 10B 不在本版范围内。参见[最终报告与测试附件](../deliverables/v4.1/)、[登录权限](v4.1-web-auth.md)和[网关配置](../deploy/public-8080/)。

> **本文档与 [v3 冻结技术契约](v3-contracts.md)、[v4 演进技术契约](v4-contracts.md) 是当前项目开发的唯一权威依据。**
> 历史阶段文档已归档至 [docs/archive/](archive/README.md)，仅供复盘与答辩存证，不再约束当前实现。
> 原始系统分层与立项基线保留在 [project-plan-v2.md](project-plan-v2.md) 与 [uml-v2/](uml-v2/README.md)；当前 v3 核心 UML 建模图集见 [agent小镇-UML建模图集-v3.pdf](uml-v3/agent小镇-UML建模图集-v3.pdf)；v4 施工任务追踪见 [GitHub Roadmap #8](https://github.com/multiAgentVillage/multiAgentVillage/issues/8)。

---

## 1. 当前基线（已完成，严禁回退）

项目当前处于 **Stage 4（`5B`：25 人并发优化与稳态压测）已验收** 状态，全部 6 个演进阶段（Stage 0 → Stage 1 → Stage 2 → Stage 3 → Stage 3.5 → Stage 4）均已收口，保留六服务 Docker Compose 拓扑（`frontend`、`api`、`runtime`、`cognition`、`postgres`、`redis`）与 14 张 PostgreSQL 业务表（迁移 head 维持 `0005_memory_embeddings`，零新增迁移/零新增枚举）：

- 完整的权威写入链：`SimulationFacade → CommandInbox → CommandProcessor → CampusWorld（runs 行锁 + UnitOfWork）→ events + outbox`。
- 完整生命周期状态机：`DRAFT → READY → RUNNING ↔ PAUSED → FINISHED / FAILED`，支持重启统一恢复至 `PAUSED` 与幂等无变化回执。
- 确定性路线移动（`segments` + 仿真时间插值）、中途转向（`replaces_action_id`）、到期 `CompleteAction`（覆盖 `MOVE` / `TALK` / `WAIT` / `JOIN_ACTIVITY`）、Outbox 顺序发布、Redis Streams 双消费组（`display` / `cognition`）与 PG 独立补偿。
- 合规原创 `60×40` 静态格子地图资产（`campus-grid-v1`，6 个功能区 / 11 个区域 / 26 个命名交互点，含同源 `tiled.json`，不写入 `config_snapshot` 与 `RunView`）及只读公开接口 `GET /maps`、`GET /maps/{map_id}`、`GET /templates/campus-v3`。
- `schema_version=3` 配置校验与确定性 4 邻域正交 A\* 寻路（共线拐点压缩复用 `segments`，中途转向吸附最近可通行格且不穿墙）。
- `CampusWorld` 完整世界动作与事件闭环：`source="model"`、`TALK`（同 `arena_id` + 视距校验 + 回合内动作锁与回合间仿真时钟租约 `locked_until_ms` 双层并发锁）、模型自主选址 `MOVE`、带 `activity_description`/`emoji`/`duration_ms`/`location_note` 的定时 `WAIT` 与 `JOIN_ACTIVITY`、`LocationState.state["notes"]`（最新 20 条 + 递增 `resource_version`）、`Activity.participants` 幂等加入与 `ActionCompleted` 结算。
- 历史演示运行（`schema_version=1`）与 W2 规则运行（`schema_version=2`）继续保持向后只读/运行兼容。
- 统一 Phaser 3 前端渲染引擎（动态异步拆包）与全 HTML/DOM 像素风叠加层：支持 `campus-grid-v1`（60×40）Tiled 瓦片地图（内存归一化补齐 tileset 尺寸，不改动 `tiled.json`）与历史 v1/v2 兼容视图、四向行走像素精灵表与解耦素材注册表、单帧零拖影相机缩放/拖拽/跟随/宽屏展开、仿真时钟驱动的防遮挡纯文本对话气泡、头顶 Emoji/纯活动描述徽章与悬停提示、低缩放紧凑名牌防遮挡与地标软避让、暂停/断线同帧冻结及 `PAUSED` 刷新零跳变与朝向还原，以及实验编辑器 `campus-v3` 模板新建与角色外观选择。
- 真实 OpenAI 兼容 Chat LLM（`ProviderAdapter`）与可插拔 Embedding（`OpenAICompatibleEmbeddingAdapter`）网关、增量迁移 `0005_memory_embeddings`（`memories.embedding` JSONB + `embedding_model`）、`CampusWorld` 静止相遇防穿墙视野扫描（`1000ms` 时间桶 + 冷却）、`MemoryRetriever` 三维加权混合语义检索（`0.8*cosine + 0.2*topic_overlap`，未开启/超时自动降级纯 `topic_overlap`）、统一强 JSON Prompt 与核心严格/附属宽容归一化（含同次输出 `memory_importance_updates` 个性化重评 `1..10` 分回写与 `MemoryView.importance` 透出）、`RuleJobWorker` `5A` 异步在途并发任务池（`LLM_MAX_CONCURRENCY`、`DECISION_JOB_LEASE_SECONDS=60`、发言中 `TALK` 认领防抖）、按单次真实 HTTP 请求原子预留/结算预算及租约过期孤儿回收、以及 `demo8_hybrid`（`6 core + 2 background`）预设与前端编辑器/工作台轻量集成。
- 动态日程规划与平等唤醒闭环（Stage 3.5，零迁移 / 零新 `EventType` / 零新 `CommandKind`）：`core` 混合角色运行期 `agent_states.plan["dynamic_schedule"]`（上限 8 条待办、懒初始化）、`DecisionService` 两阶段独立批量规划（`campus-v3-plan-1`，未来待办归零且非对话/非移动时触发、单次无重试、`min_remaining=2` 预算保护）+ 统一主决策（`campus-v3-unified-2`）置顶固定「我的后续日程」板块与实时 `schedule_updates` 经 `ProposeAction` 原子落库、非 `TALK` 动作（`MOVE`/`WAIT`/`JOIN_ACTIVITY`）精确到点由 `wake_due()` 中途唤醒并允许模型续做或切换且 `TALK` 期间不误淘汰到点日程、全部 3 条对话结束路径（正常 `ActionCompleted`、对方离开/25s 超时 `ActionInterrupted`）平等唤醒空闲角色并双向刷新 `encounter_cooldowns`、中文化 `ScheduleDue` 与对话结束 `trigger_summary`，以及 `AgentView.current_goal` / `AgentDetail.schedule` 与前端工作台纯文本只读日程卡片透出。
- 25 人并发规模化优化与稳态观测闭环（Stage 4 / `5B`，零迁移 / 零新枚举）：`CampusWorld` 实体级显式脏标 + `PostgresWorldRepository` 增量字段对比脏写与轻量读取（25 人热路径 0 移动触发 0 条 `UPDATE agent_states`，N 人移动仅写对应脏行）、`DecisionReadService` PostgreSQL `DISTINCT ON` + SQL 聚合计数；`NoticePublished.payload.is_broadcast` 全体广播防预算雪崩（全员落库 `memories`，仅唤醒 `core` 走模型、`background` 仅在定向通知或被 `TALK` 搭话时升级）；`RuleJobWorker` 在途池（`DECISION_WORKER_CONCURRENCY >= 16`）与上游 `LLM_MAX_CONCURRENCY=8` 信号量解耦防止慢 LLM 饿死背景规则任务，叠加 `OutboxDispatcher.drain()` 同 tick 多轮顺序排空与 100 批大小校准消除单 Run Outbox 吞吐天花板；`GET /templates/campus-v3?preset=town25` 25 人分层预设（`8 core + 17 background`、覆盖 26 交互点、默认 `max_model_requests=1200`、25 套原创四向像素精灵 `student-1..25.png`）；独立只读可观测接口 `GET /runs/{run_id}/metrics`（预算、模型调用、规则降级、延迟均值/P95、Outbox、Redis Streams `pending/lag`）与前端 25 人工作台（搜索/分层与状态筛选/定高滚动/镜头跟随/可折叠 26 地点、广播与 25 人多选通知器、低缩放智能名牌过滤与「全部名牌」开关、最多 4 并发气泡、1000 条滑动事件窗口与 300ms WS 合批刷新）以及可复用压测脚本 `scripts/soak_test_25.py`。

---

## 2. 明确废止的旧限制 vs 永久保留的工程红线

### 已废止的旧阶段限制（不再生效）
- 废止旧 W2 的三人 ABC 文件写入隔离禁令（不再限制单人/Agent 修改 `decisions.py`、`bootstrap.py`、`api/` 或 `frontend/`）。
- 废止“固定 5 地点、8 角色、1 活动”的硬编码上限（保留 v1/v2 兼容，新功能在 `schema_version=3` 放开）。
- 废止“全程不调用模型”与“不引入前端游戏引擎”的 W2 阶段限制。

### 永久保留的架构红线（不可破坏）
1. **领域依赖纯洁性**：`backend/app/domain/` 严禁导入 `fastapi`、`sqlalchemy`、`redis`、`asyncpg`、`openai`、`anthropic` 或 `app.infrastructure`。
2. **单一权威写入边界**：所有世界状态变更（移动、对话、停留活动、环境状态更新、生命周期与时钟推进）必须经由 `CommandProcessor` + `CampusWorld` + `UnitOfWork`（持 `runs` 行排他锁）原子提交。`cognition`、HTTP 路由与前端严禁直接改写权威世界表。
3. **外部 I/O 在事务外**：大模型 API 调用与 Redis 发布/消费严禁持有数据库世界锁或世界事务。
4. **不可原地修改历史迁移**：禁止修改已发布的 `0001_baseline.py`、`0002_core_schema.py`、`0003_w2_runtime.py`、`0004_v3_interaction.py`、`0005_memory_embeddings.py`；数据库变更只能新增 `0006_*` 及后续迁移，并通过 `alembic check`。
5. **前端只读与冻结语义**：无论采用何种渲染引擎（Phaser/PixiJS），前端只消费后端权威状态与事件做平滑插值；进入 `PAUSED`、`FINISHED`、`FAILED` 或断线时必须立刻冻结动画与时钟外推。模型生成文本一律按纯文本渲染，禁止注入 HTML。
6. **密钥与素材合规**：服务器模型密钥仅放后端 `.env`，个人凭据按 v4 §4.2 仅限 API 临时内存，严禁通过 `VITE_*` 暴露；第三方美术素材必须合规并登记至 [THIRD_PARTY_ASSETS.md](THIRD_PARTY_ASSETS.md)。

---

## 3. 五大闭环目标

最终目标是在保持现有后端高鲁棒架构的前提下，达成接近斯坦福小镇（Generative Agents）的多智能体格子地图视觉效果与 25 人并发互动能力：

1. **模型接入与感知记忆层**：接通真实 LLM 网关与预算降级；实现基于格子半径与房间边界的局部视野感知、相遇冷却、记忆写入与 Top-K 检索。
2. **世界动作完备化**：在 `CampusWorld` 放开 `TALK`、模型自主选址 `MOVE` 及带自由文本描述/Emoji/时长的停留活动（`WAIT`/`JOIN_ACTIVITY`）与地点环境状态更新（复用现有 JSONB 字段）。
3. **统一精简提示词系统**：设计强 JSON 约束的决策与对话 Prompt，覆盖全部角色行动，带 Pydantic Schema 校验与规则兜底。
4. **格子地图与游戏渲染引擎**：引入静态 Tiled 瓦片地图资产（`map_id` + `schema_version=3`）、后端 A\* 寻路（压缩拐点复用 `segments`），前端替换为 Phaser/PixiJS 渲染角色动画与对话气泡，严格保持暂停/恢复一致性。
5. **25 人并发与性能优化**：实现异步并发决策池、长租约、仓储脏写优化、25 人分层角色包与前端 25 人管理/镜头跟随。

---

## 4. 严格执行次序与里程碑验收标准（DoD）

为消除“空间模型重写”和“Worker 并发重写”两类返工，目标 4 拆分为 `4A`（空间底座）与 `4B`（游戏渲染引擎），目标 5 拆分为 `5A`（LLM 必备并发底座）与 `5B`（25 人规模化优化），并在 Stage 3 与 Stage 4 之间插入轻量的 **Stage 3.5** 补齐动态日程规划与对话结束平等唤醒闭环，按以下 6 个阶段严格推进：

| 阶段 | 状态 | 包含目标 | 推荐协作/编排模式 | 核心交付物 | 量化过关门槛（DoD）与验收记录 |
| --- | --- | --- | --- | --- | --- |
| **Stage 0** | ✅ 已完成 | 契约冻结与文档收口 | Orchestrator | 历史文档归档、[current-roadmap.md](current-roadmap.md)、[v3-contracts.md](v3-contracts.md)、[THIRD_PARTY_ASSETS.md](THIRD_PARTY_ASSETS.md)、`AGENTS.md` | 零业务代码改动；原有后端本地测试、前端类型检查/单测及 `build_plan_v2.py` 全通过 |
| **Stage 1** | ✅ 已完成 | `4A` 空间底座 + `2` 世界动作完备化 | Orchestrator + `/plan` | 静态合规 Tiled 地图资产（`campus-grid-v1` 60×40）、`schema_version=3`、确定性正交 A\* 寻路（输出 `segments`）、`CampusWorld` 完整支持 `TALK`（双层并发锁）/自由 `MOVE`/定时停留活动/环境 `notes`、迁移 `0004_v3_interaction` | **2026-11-27 验收通过（全程零 LLM 调用）**：后端本地单测 `253 passed, 15 skipped`（含 W1/W2 回归、全点对 A\* 不穿墙、双层 `TALK` 回合间隙防插话/防死锁、`ActionCompleted` 与暂停/停止冻结）、`0004` 离线 DDL 与 ORM 一致性校验通过、前端 `typecheck + 14 tests + build` 全绿；真实 PG 测试套件 `test_v3_persistence.py` 已随库就绪 |
| **Stage 2** | ✅ 已完成 | `4B` 前端游戏引擎与气泡展示 | `/teamwork`（Swarm 并行）+ `/browser` 验收 | 统一 Phaser 3 替换旧 SVG 地图渲染（兼容 v3 格子地图与 v1/v2）、可替换像素素材注册表与脚本生成原创 PNG、四向行走动画、全 HTML/DOM 像素风叠加层（低缩放防遮挡名牌/头顶 Emoji 与纯活动悬停提示/防遮挡防 XSS 对话气泡）、相机缩放拖拽跟随与宽屏展开、编辑器接入 `campus-v3` 模板 | **2026-11-28 验收通过（零后端改动，迁移 head 保持 `0004_v3_interaction`）**：前端 `typecheck + 29 tests + build`（独立 `phaser` 异步分包 `318.49 kB gzip`）全绿；本地与远端六服务 Docker Compose 后端回归 `253 passed, 15 skipped`；真实 Chromium 浏览器验收通过 W2 兼容运行、v3 60×40 四向沿路行走、相机缩放/拖拽自动解除跟随/宽屏展开、3 组并发气泡零重叠与 `<script>`/`<img>`/`<b>` 纯文本防 XSS、头顶 Emoji 与纯活动徽章悬停提示正常且不阻断画布拖拽、`35%` 紧凑全览 8 名牌 28 组两两零重叠且暂停 2s 零抖动、行走中 `PAUSED` 后刷新页面 `maxDelta = 0` 零跳变且行走朝向精确还原 |
| **Stage 3** | ✅ 已完成 | `1` 模型/感知/记忆 + `5A` 并发 Worker + `3` 统一 Prompt | Orchestrator + `/plan` + `/goal` | 真实 OpenAI 兼容 `ProviderAdapter`、可插拔 Embedding 适配器与迁移 `0005_memory_embeddings`、`RuleJobWorker` 异步在途并发池 + 60s 租约 + 按请求原子预算预留与孤儿回收、`vision_r` + 同 `arena` 静止相遇感知与冷却、Top-K 混合语义检索（自动降级 `topic_overlap`）、统一强 JSON Prompt（四类动作 + 个性化 `memory_importance_updates` 回写 + 核心严格/附属宽容归一化）、规则兜底、`demo8_hybrid` 预设（`6 core + 2 background`）与前端编辑器轻量模式/预设切换 | **2026-11-29 双层验收全绿**：① 自动化层：后端本地全量 `276 passed, 16 skipped`（含 `0005` 迁移链与离线 DDL、领域层纯净性 AST 审计、无字面重合 Embedding 语义召回与超时降级、统一 Prompt 校验与个性重要度回写、并发任务池与 `demo8_hybrid` API 契约），远端独立 `campus_test` 库 `alembic upgrade head && alembic check` 通过、`RUN_POSTGRES_TESTS=1 RUN_REDIS_TESTS=1` 核心持久化套件 `21 passed`（含闭环改道/Embedding 持久化/并发预算预留与租约孤儿回收），前端 `typecheck + 29 tests + build` 全绿；② 六服务 Docker + DeepSeek (`deepseek-chat`) 真实联调与浏览器验收：`demo8_hybrid` 仅耗 `12/22` 次请求零 `actor_busy` 即跑通两组 3 轮并发真实对话 + 林夏改道前往 `library-carrel` + `memories.importance` 个性化重评（`9/10` vs `2/10`）+ 背景角色零模型消耗 + `EMBEDDING_ENABLED=false` 无感降级，`max_model_requests=2` 小预算运行精确于 `used=2, reserved=0` 自动回退规则（`2 model + 8 rule`）且零崩溃，日志验证零密钥泄漏，浏览器 0 控制台错误 |
| **Stage 3.5** | ✅ 已完成 | 动态日程规划 + 平等唤醒闭环 | Orchestrator + `/plan` | **零迁移 / 零新 `EventType` / 零新 `CommandKind`**：① `core` 角色运行期 `agent_states.plan["dynamic_schedule"]`（上限 8 条待办、懒初始化），两阶段独立批量规划（未来待办归零且非对话/非移动时触发、单次无重试、保留 `>=2` 剩余预算防饿死主决策）+ 统一决策 JSON 可选 `schedule_updates`（`add`/`update`/`cancel`、相对秒数优先）经 `ProposeAction` 原子落库；② Prompt 固定板块展示「我的后续日程（含倒计时与优先级）」；③ 非 `TALK` 动作（`MOVE`/`WAIT`/`JOIN_ACTIVITY`）精确到点由 `wake_due()` 中途唤醒并允许模型自主续做或切换动作，`TALK` 期间不自动淘汰到期日程；④ 全部 3 种对话结束路径（正常 `ActionCompleted`、对方离开/25s 超时 `ActionInterrupted`）平等唤醒双方空闲角色、双向刷新 `encounter_cooldowns` 并补齐 `ScheduleDue` 及对话结束中文 `trigger_summary`；⑤ `AgentView.current_goal` 与 `AgentDetail.schedule` 透出动态日程及前端工作台轻量只读展示 | **2026-12-02 双层验收全绿（零新增迁移/枚举，head 维持 `0005_memory_embeddings`）**：① 自动化层：本地后端全量 `285 passed, 16 skipped`（含 Stage 3.5 8 组离线单测与领域纯净性/零迁移/零新枚举审计），前端 `typecheck + 29 tests + build`（独立 `phaser` 异步分包 `318.49 kB gzip`）全绿；远端独立 `campus_test` 库 `alembic upgrade head && alembic check` 通过（`No new upgrade operations detected`），开启 `RUN_POSTGRES_TESTS=1 RUN_REDIS_TESTS=1` 的全量后端套件 `359 passed, 0 failed`（含 Stage 3.5 两阶段规划落库、非 `TALK` 中途 `ScheduleDue`、全部 3 条对话结束路径双端平等唤醒与 W2/v3 全回归；宿主机 `/frontend` 地图同步校验已在本地通过）；② 远端六服务 Docker + DeepSeek (`deepseek-chat`) 真实联调与 Chromium 浏览器验收：`demo8_hybrid` 实盘运行 85.7s 共完成 `44/44` 成功请求（`4` 次 `campus-v3-plan-1` 批量规划 + `40` 次 `campus-v3-unified-2` 统一决策，`reserved=0`）、背景角色 `0` 模型调用、5 段对话结束后双端平等唤醒（`8` 个后置唤醒任务）且 20s 内同对重复搭话 `0` 次、李沐对话中通过 `schedule_updates` 实时改期、全员按情报与动态日程汇聚读书会（`library-carrel`）与摄影打卡（`plaza-fountain`）且多次触发 `JOIN_ACTIVITY` 中途 `ScheduleDue` 优雅续做，`max_model_requests=2` 小预算运行精确收敛 `used=2, reserved=0` 平稳回退规则（`1 model + 12 rule`）；全服务日志与前端构建产物密钥扫描 `0` 命中，浏览器实测渲染地图、152 条事件时间线与「后续日程」纯文本侧栏卡片正常且 `0` 控制台/页面报错 |
| **Stage 4** | ✅ 已完成 | `5B` 25 人并发优化与稳态压测 | Orchestrator + `/plan` + `/browser` 验收 | **零迁移 / 零新枚举（head 维持 `0005_memory_embeddings`）**：① `CampusWorld` 显式脏标 + `PostgresWorldRepository` 增量脏写/轻量读取、`DecisionReadService` `DISTINCT ON` 聚合优化；② `NoticePublished.payload.is_broadcast` 广播防雪崩、`RuleJobWorker` 在途池（16+）与 `LLM_MAX_CONCURRENCY=8` 解耦信号量、`OutboxDispatcher.drain()` 多轮顺序排空与批大小/Compose 环境变量透传校准；③ `town25` 25 人分层预设（`8 core + 17 background`、26 交互点、默认预算 `1200`）+ `student-9..25.png` 25 套独立像素精灵；④ 独立只读 `GET /runs/{run_id}/metrics` 与前端可折叠运行观测卡、25 人搜索/筛选/定高滚动/镜头跟随、多选通知器、低缩放名牌过滤与 4 气泡上限、1000 条滑动事件窗口与可复用 `scripts/soak_test_25.py` | **2026-12-14 独立复核验收全绿（零新增迁移/枚举，head 维持 `0005_memory_embeddings`）**：① 自动化与配置回归层：定点修复回归后本地后端全量 `293 passed, 17 skipped`（含脏标/广播防雪崩/并发信号量解耦/`OutboxDispatcher.drain()`/`DECISION_WORKER_CONCURRENCY=""` 空串兼容/`soak_test_25` 广播 `to_agent_id` 过滤单测/`town25` 与 `/metrics` 契约、领域纯净性审计及宿主机 `/frontend` 地图同步校验），前端 `typecheck + 32 tests + build`（独立 `phaser` 异步分包 `318.49 kB gzip`）全绿，远端 `docker compose config -q` 通过且 6 项 Stage 4 调优变量透传完整；远端独立 `campus_test` 库 `alembic check` 零变更、`RUN_POSTGRES_TESTS=1 RUN_REDIS_TESTS=1` 容器内全量 `367 passed, 0 failed`（因容器无宿主机 `/frontend` 挂载排除 `tiled_json_sync` 1 项，宿主机本地已通过，完整去重口径合计 `368/368`；含真实 PG 25 人脏写 SQL 次数断言：0 移动 0 条 `UPDATE agent_states`、3 移动 ≤3 条）；② 六服务 Docker + DeepSeek (`deepseek-chat`) 稳态压测与 Chromium 验收：Stage A 120s 纯规则 25 人压测 `11/11` 全通过（`state P50=27.1ms / P95=46.2ms`、`outbox=0`、`pending/lag=0/0`）；Stage B `max_model_requests=4` 精准收敛 `used=4, reserved=0, rule_fallbacks=14, outbox=0`；Stage C 11 分钟（`660.5s` 仿真时间 / `661.4s` 墙钟）`town25` DeepSeek 混合实盘连续运行产出 `3,093` 事件、`193` 次移动/`183` 次到达（峰值 `10` 人并发移动）、`81` 组对话/`218` 条 `MessageDelivered`（峰值 `4` 组并发对话）、`501/501` 模型调用成功（`0` 失败/`0` 超时、均值 `1139ms` / P95 `1534ms`、`budget=501/1100, reserved=0`、`rule_fallbacks=7`、`failed_jobs=0`）、`GET /state` P50 `35.0ms` / P95 `96.7ms`（Max `127.3ms < 250ms`）、峰值 `outbox=4` 收尾 `0`、Redis Streams `cognition` & `display` 均 `pending=0, lag=0`；DB 核验全体广播向全员 `25/25` 写入记忆并严格仅唤醒 `8` 核心/`0` 背景（全程 24 次背景模型调用 100% 来自 `MessageDelivered`×23 与定向通知×1）；Stage D 自动关闭 `LLM_ENABLED=false` 且全服务日志与前端产物密钥扫描 `0` 命中；真实 Chromium（1440×900）验收 25 人地图渲染与「全部名牌」切换、搜索/分层/状态筛选与 `叶清` 镜头跟随、运行观测卡、多选通知器背景升级提示、1000 条滑动事件时间线、`town25` 编辑器及 `PAUSED` 重载零跳变全部通过（`0` 控制台/页面报错） |

---

## 5. v4 演进目标与分阶段实施顺序（Stage 5 → Stage 10B）

在已完成 Stage 0 → Stage 4（25 人并发稳定底座）的基础上，团队通过 [GitHub Roadmap #8](https://github.com/multiAgentVillage/multiAgentVillage/issues/8) 确立了下一代 **v4 演进方向**（将沙盒升级为具备**零 LLM 存档回放、清华园可爱像素地图、24 小时作息与群体知识传播、昼夜光影、动态世界物体、第一人称玩家扮演及强推理悬疑剧场**的互动校园世界）。

按 **Stage 5 → 6 → 6.1 → 7 → 7.1 → 10A → 8 → 9 → 10B** 推进。每个阶段开工前须先通过 `/grill-me` → `/plan` 冻结 [v4-contracts.md](v4-contracts.md) 对应章节，通过该阶段 DoD 后合并回 `main`。

Issue [#4](https://github.com/multiAgentVillage/multiAgentVillage/issues/4) 分三个批次验收。Phase 1 已独立通过，Phase 2 按负责人决定以本批验证和最终核查收口，不再另设独立验收。负责人已批准将 Issue #7 的通用认知能力拆为 Stage 10A，在 Stage 7.1 后独立实施与验收。Stage 8、9 不构成前置条件。悬疑玩法留给 Stage 10B。

| 阶段 | 状态 | 对应 Issue | 推荐协作/编排模式 | 核心交付物 | 量化过关门槛（DoD） |
| --- | --- | --- | --- | --- | --- |
| **Stage 5** | ✅ 已完成 | [#2](https://github.com/multiAgentVillage/multiAgentVillage/issues/2) | Orchestrator + `/plan` | **零迁移 / 零新枚举（head 维持 `0005_memory_embeddings`）**：① `GET /runs` 扩展筛选/分页与元信息、`DELETE /runs/{run_id}`（禁删 `RUNNING` 返回 `409`、持行锁事务级联清理 11 张子表且不破坏关联实验模板）及 `display`/`cognition` 消费者已删 Run 防毒丸加固；② 领域层 `WorldMemento` 与按事件类型可扩展投影器 `replay_projector.py`（含 `location_note_id` 权威等价透传与动态日程参考口径边界）、`CommandProcessor` 事务内定期自动快照（`SNAPSHOT_EVENT_INTERVAL=500` + `RunStopped`）、纯只读零写锁零 LLM `ReplayService` 及 4 个只读回放接口（`/replay/meta`、`/replay/state`、`/replay/events`、`/replay/agents/{id}` 防剧透历史记忆）；③ 前端「历史存档管理」宽抽屉（关键词/状态/模式/`map_id` 地图筛选）、「实时监控 / 零 LLM 回放」模式切换器、同构可扩展 TypeScript 投影器（每 250 事件内存关键帧 0ms 拖拽 + 超 20,000 事件自动回退后端寻址）与复用 Phaser 3 的确定性虚拟回放时钟播放器（`0.5x/1x/2x/4x/8x`、±5s、点击时间线含同毫秒事件精确 `seq` 跳点、空格快捷键）；④ 优化 `backend/Dockerfile` 依赖层仅绑定 `pyproject.toml` 避免改业务代码重复下载依赖 | **2026-12-15 四层验收与独立复核收口全绿（零新增迁移/枚举，head 维持 `0005_memory_embeddings`）**：① 后端本地全量 `302 passed, 18 skipped, 0 failed`（含 Stage 5 领域纯净性/零迁移/零新枚举审计、`WorldMemento` 完整性与只读守卫、`v1/v2/v3` 与带 `location_note` 的 `WAIT`/`JOIN_ACTIVITY` 有无快照逐字段等价、未来事件透传、定期快照、存档筛选与 `200/404/409` 删除契约）；② 远端独立 `campus_test` 库 `docker compose config -q`、`backend/Dockerfile` 缓存重建（`20.7s`）、`alembic upgrade head && alembic check` 零差异通过，`RUN_POSTGRES_TESTS=1 RUN_REDIS_TESTS=1` 容器内全量 `379 passed, 1 skipped, 1 deselected, 0 failed`（宿主机本地均已通过，完整去重口径 `381/381`；含真实 PG 带 `location_note` 有/无快照回放逐字段一致且 `0` 次 `model_calls`、防剧透记忆、`map_id` 筛选、11 表级联清理保实验模板、Redis Streams 已删 Run 防毒丸跳过与存在 Run 伪造/篡改事件 `ValueError` 反向断言），容器日志密钥扫描 `0` 命中；③ 前端 `npm run typecheck && npm test && npm run build` 全绿（`38 passed, 0 failed`，含 `location_note_id` 与同毫秒多事件 `projectAtSeq` 单测，`phaser` 独立分包 `318.49 kB gzip`）；④ 真实 Chromium（1440×900）验收通过历史存档 `map_id` 筛选联动 `GET /runs?map_id=` 且 Phaser 画布零卸载、`PAUSED` 态安全删除、Stage 4 留存 25 人 `3,069` 事件混合运行零 LLM `4x` 回放/暂停冻结/同毫秒多事件（`628280ms` `#3058` vs `#3061`）精确跳点联动与防剧透记忆（`484/1100` 消耗不变、零 WebSocket）、以及 `v2` 兼容视图回放（`0` 控制台报错、`0` HTTP ≥ 400） |
| **Stage 6** | ✅ 已完成 | [#3](https://github.com/multiAgentVillage/multiAgentVillage/issues/3) | `/plan` + `/browser` 验收 | **零迁移 / 零新枚举（head 维持 `0005_memory_embeddings`）**：① 浓缩版清华园静态格子地图 `tsinghua-grid-v1`（`84×56`，8 分区 / 22 独立 `arena_id` 区域含照澜园教授独栋与紫荆宿舍单人间/301–303 四人间 / 54 语义 `location_id` / 259 互不重叠可通行物理 `slots`，座位与床位落点位于家具正上方且床头保持碰撞阻挡）与同源开源 `tiled.json`/`tileset.png` + 3 组 2.5D 清华地标（二校门/大礼堂/荷塘八角亭，含穿门/入亭遮挡分层）；② 「语义 `location_id` + 后端软 `slots`」单写锁分配器（空闲优先、满员软降级永不拒 `MOVE`、同目标防抖、旧地图无缝退化）及开局/Stage 5 回放确定性错开落位等价；③ 极简两层环境信息（静态只读 `info_text` 注入 Prompt 且零写入 `notes`/`memories` + 动态 `location_note` 全开放无白名单）与 Prompt 排版校准（移除两级折叠、`【相关记忆】` 位于 `【可前往地点】` 之前、`max_input_tokens_per_call=8000`）；④ 17 全核心预设 `tsinghua17_hybrid` / `tsinghua17`（2 教授 + 1 辅导员 + 3 研博 + 11 本科，303 宿舍预留 `(80, 7)` 淡青空床给 Stage 9 玩家化身）；⑤ 双轨合规皮肤引擎（本地 `.gitignore` 屏蔽的 Hana Caraka v3 精拼底图/前景/8 帧水波/4 帧 `64×128` 瀑布与 26 套 `8×4` `40×40` 精灵，缺失或 `?skin=default` 时零 404 回退 100% 开源默认皮肤）与 Phaser `PHASER_DEPTH` 深度分段（预留 Stage 7 `5000..5999`、Stage 8 `70..89`）及暂停/断线同帧冻结；⑥ 实验编辑器单行紧凑工具栏、动态像素头像裁切（`spritePortraitStyle`）、CSS `--z-*` 分层令牌（`--z-focus-atlas: 900 < 1000`）与 `1280×720` / `1440×900` / 宽屏 / 专注地图防遮挡治理 | **2026-12-19 修复复验**。本地后端 `309 passed, 19 skipped, 0 failed`，前端类型检查、49 项单测、带和不带 Hana 的构建均通过。远端复用依赖清单相同的后端镜像离线构建，在独立 PostgreSQL 与 Redis 上只读挂载地图及 `scripts/soak_test_25.py`，`389 passed, 0 skipped, 0 failed`，`alembic check` 无差异，迁移头仍为 `0005_memory_embeddings`。四个应用服务更新后，两个清华园模板接口均返回 8000，三个后端服务 `LLM_ENABLED=false`，`RUNNING=0`。Chromium 使用真实领域事件构造的本地接口响应，在四种视图和三种皮肤模式下复验，303 对话样本中气泡与名牌重叠数为 0。新建清华园预设默认上限 8000，满载样本的决策与规划分别保留 12、6 条记忆及全部 54 个地点。既有运行与手动上限不变，同一决策样本在 4000、3000 上限下分别仅保留 4、0 条完整记忆。<br>**2026-12-18 Phase A 视觉定稿（v11）+ Phase B 本地/远端四层全绿验收收口（零新增迁移/枚举，head 维持 `0005_memory_embeddings`，零商业素材入库）**：① 本地自动化层：后端全量 `308 passed, 19 skipped, 0 failed`（含 Stage 6 地图/软槽位/回放/Prompt/领域纯净与零迁移/零新枚举审计），前端 `npm run typecheck`、`47 passed, 0 failed` 单测与 `npm run build` 全绿（`phaser` 独立分包 `318.49 kB gzip`）；② 远端六服务 Docker Compose 与真实 PG/Redis 验收：`docker compose config -q`、`api`/`frontend` 重建与六服务健康检查全通过；独立 `campus_test` 库 `alembic upgrade head && alembic check` 通过（`0005_memory_embeddings (head)`，`No new upgrade operations detected`）；挂载 `/frontend` 开启 `RUN_POSTGRES_TESTS=1 RUN_REDIS_TESTS=1` 的容器全量后端套件 **`387 passed, 1 skipped, 0 failed`**（含新增真实 PG 用例 `test_stage6_persistence.py` 验证开局床位错位、食堂软槽位分座、只读 `info_text` 零库污染与零 LLM 回放等价，及全部 Stage 1–5 持久化与 `tiled.json` 同步回归）；③ 远端线上六服务冒烟与密钥审计：API 契约（54 语义地点/259 slots/17 全核心预设）、Nginx 开源与 Hana v3 皮肤资源全 HTTP 200、`tsinghua17` 零 LLM 实时闭环（真实 `runtime`/`cognition` 推进 `3913ms` / `20` 事件 + 303 空床 `(80,7)` + Stage 5 回放一致 + 清理复原）、前端构建包与容器日志密钥扫描 `0` 命中、近 15 分钟 `0` 未捕获异常；④ 真实 Chromium 多分辨率验收（`1440×900`、`1280×720`、宽屏展开与「专注地图」）：单行紧凑编辑器、Hana `40×40` 精灵与 303 空床位、水波/瀑布与角色暂停冻结（`maxDelta=0`）、`--z-focus-atlas: 900` 与 `CampusDirectory` 只读 `info_text`、零横向滚动条、`?skin=default` 开源降级、`campus-grid-v1` 兼容及 Stage 5 零 LLM 回放（`0` 运行时控制台报错、`0` HTTP ≥ 400） |
| **Stage 6.1** | ✅ 已完成 | Stage 6 专项 | 已确认计划 | [家具落点、端点寻路与朝向](v4-contracts.md#36-stage-61-家具落点与通行已批准)，Hana v4 | [验收记录](#stage61) · 129 个使用位，66,822 条有向路径，零中途穿越，零不可达 |
| **Stage 7 Phase 1** | 已独立验收通过（负责人确认） | #4 | 独立施工与验收 | [校园时间、日程、作息、睡眠与经历记忆](v4-contracts.md#stage7) | 17 人两日规则运行、混合决策、预算与降级、睡眠隔离、并发、零 LLM 精确日程回放；真实模型观察单列。 |
| **Stage 7 Phase 2** | ✅ 验收通过，已同步原服务器 | #4 | 本批最终核查 | [公共活动真实性与群体知识传播 · 验收结论与实盘证据](stage7-phase2-acceptance.md#phase2-final) | 525 项后端和 55 项前端测试通过。三轮全日与专项合计 9 份归档，87 个回放位置一致，43 段公开发言对应 307 条来源记忆。 |
| **Stage 7.1** | ✅ 本地与美术验收通过（BYOK 保持默认关闭） | [#4](https://github.com/multiAgentVillage/multiAgentVillage/issues/4) | 游戏工作台、Hana v5、昼夜与动作、个人密钥 | **2026-12-22 负责人确认验收通过**，详见[验收记录](stage71-acceptance.md)。 | 覆盖游戏式主菜单与三组配置中心（含 v3 人物增删，清华园上限 18 人）、Hana v5 昼夜光照与 9 盏路灯、18 张床数据驱动躺卧对齐、全套 2px 阶梯像素气泡/微章/标签详情、回放日程零请求与记忆零闪烁刷新；前端 `typecheck + 62 tests + build`、后端离线 `439 passed, 20 skipped`、`verify_hana_motion.py`、`workbench_check.py` 与 `visual_matrix.py qa3` 全绿。个人密钥保持 `BYOK_ENABLED=false` 默认关闭，待隔离 PG/Redis 与完整 Worker 联调后再按需启用。 |
| **Stage 10A** | [专项与部署记录](stage10a-acceptance.md)，待[48 小时对照](stage10a-48h.md)与完整验收 | [#7](https://github.com/multiAgentVillage/multiAgentVillage/issues/7) | [分期计划与验收](v4-contracts.md#stage10a-plan) | [多轮认知上下文、长期记忆整合与自主反思推理](v4-contracts.md#stage10a)。`0006_cognitive_memory`、已提交经历与规则连续性、条件反思每人每校园日最多 4 次、明确约定主动提醒、可选多日预算分配 | 13 项场景分层验收。零越权、零虚假执行、零重复、零超额、回放零模型调用。先同条件基线和小规模模型对照，再做 17 人完整仿真，公开效果、成本与局限。 |
| **Stage 8** | ⏳ 待开始 | [#5](https://github.com/multiAgentVillage/multiAgentVillage/issues/5) | Orchestrator + `/plan` | 增量迁移 `0007_world_objects`、`PlaceObject` 上帝模式实时投放/移除物体、角色 `PICK_UP` / `PLACE` 动作（硬编码禁销毁）、房间局部 `ObjectObserved` 感知写入记忆与前端物体图标渲染 | 用户运行中可向指定房间投放自定义物体、AI 进屋触发 `ObjectObserved` 并在对话/行动中引用、AI 可拾取藏匿但无法销毁、回放兼容物体轨迹、`alembic check` 通过 |
| **Stage 9** | ⏳ 待开始 | [#6](https://github.com/multiAgentVillage/multiAgentVillage/issues/6) | Orchestrator + `/plan` + `/browser` 验收 | 复用 `AgentState` 扩展 `tier="player"` + `source="human"`、`MOVE` 任意可通行格 `target_tile` A\* 寻路、`RuleJobWorker` 跳过玩家不抢控、含玩家对话租约放宽（60–90s）、前端第一人称点地行走/实时聊天回复栏/身边拿放物体 | 玩家在清华园自由走动、被 AI 主动发现搭话并实现多轮真实打字交流、身边拿放物体可被进入房间的 AI 感知、整局互动可由 Stage 5 零 LLM 回放且零 XSS/锁冲突 |
| **Stage 10B** | ⏳ 待开始 | [#7](https://github.com/multiAgentVillage/multiAgentVillage/issues/7) | `/plan` + `/boost` + 实盘调优 | 复用 10A 已验收的通用认知，新增剧本私密目标/记忆隔离、权威物证校验 `ACCUSE` 定罪动作、`tsinghua_mystery` 悬疑破案与栽赃剧本预设 | 多轮 DeepSeek 实盘稳定跑通「初始犯错藏匿 → 对话排查时间线 → 进屋触发 `ObjectObserved` → 凭权威物证定罪」及「用户投放伪证栽赃 / 亲身探案」闭环，无幻觉物证定罪，并沉淀可零 LLM 离线回放的示范存档 |

> **阶段安全里程碑与后续预留**：Stage 5–7.1（存档回放、清华园昼夜作息与群体活动）、Stage 10A（通用认知）、Stage 8–9（世界物体 + 第一人称玩家扮演）、Stage 10B（悬疑剧场）构成四个可独立演示的安全里程碑。地点动态关闭（`CloseLocation`）与活动改期（`ChangeActivityTime`）仍保留为按需扩展契约，兼容当前空间与动作底座。

<a id="stage61"></a>

### 5.1 Stage 6.1 清华园家具专项验收记录

基线为 `bf7f83e`。地图和 Hana 过去各自维护坐标，逻辑可达也不能保证座位画在同一位置。现在地图生成源定义家具类型、格心、使用方向、桌面中心与占地，生成 manifest 和 Tiled。Hana 按格心与人物参考点反推贴图起点。保留 8 分区、22 区域、54 地点、259 槽、18 个阻挡床头及 303 预留床 (80,7)。无数据库迁移、新命令、新动作或新事件。静态地图仍用原 ID，旧运行未改写，旧路径与新布局可能不吻合。

| 复核项 | 旧基线 | 修复后 |
| --- | --- | --- |
| 按地点和指定家具类型核算的缺口 | 32 位，含未配置长椅的 12 位，草坪 4 把散椅不计为长椅 | 0。18 床、76 椅及餐凳、12 礼堂席、12 长椅位、11 沙发位均有实际使用区 |
| A* 有向非自环路径中途经过家具 | 39,984 / 66,822，涉及 113 个不同家具格 | 0 / 66,822，含压缩折线逐格展开校验 |
| 仅允许家具作端点时无法从公共通道到达 | 3 格，礼堂 (38,14)、(45,14) 及湖畔 (5,30) | 0 / 259 |
| 静止方向 | 到达时沿用行走方向 | 行走优先，其次对话对象、家具预设、原方向。90 个站位和 40 个自由位无家具朝向 |

旧路线对照使用基线 manifest 的原始坐标及无端点限制的四邻域 A*，以同地点同序号的使用类型标记经过的家具。旧图不可达数字是单独套用新禁穿规则的结果。家具缺口按原绘制数量统计，未将已画出但偏位的座椅重复计为缺失。

| 区域 | 施工与独立目验重点 |
| --- | --- |
| 301–303 | 每间分别补 2 把椅子，形成 4、4、3 个书桌位。301 四人隔桌对坐，302 两横床床头向外。检查唐墨从 303 床位去书桌时绕开宋琪。 |
| 研博、辅导员、起居厅 | 201 侧向椅对桌，202、203 与 101 办公椅按坐垫重定位。访客和书架前保留站位。两组双人沙发各自对齐，起居厅茶几让开 (69,22)。 |
| 照澜园 | 教授床和书案椅、会客椅按格心摆放。移开床边通行处的小柜，校准落地钟，门厅茶座独立。 |
| 图书馆 | 20 阅览位双侧相向。研习桌补 3 椅共 6 位。阅读角单人家具换双人侧沙发，补 1 位。 |
| 大礼堂 | 补 4 席至 12 席，朝北看台，拆除座席前阻断出入的桌子。壁炉沙发保留 2 位。 |
| 食堂、咖啡角 | 补 6 个餐凳至 12 位，桌面避开上侧走道。咖啡角 3 个沙发位，吧台 4 站位，取消 2 把装饰凳，木桶占地阻挡。 |
| 清华学堂 | 12 把课椅朝讲台，圆桌 6 位朝桌心，落地钟占地阻挡。讲台、书架、公告牌等继续使用站位。 |
| 室外 | 草坪 4 组双人长椅，湖畔 2 组双人长椅，中间留通道。观景点、道路仍可通行。 |

仅 4 个槽位移动一格，按原槽位顺序列出。301 书桌第 3、4 位分别为 (59,5) → (59,6)、(60,5) → (60,6)。荷塘湖畔第 1、2 位分别为 (5,30) → (5,29)、(4,30) → (4,31)，地点代表格随首槽更新。碰撞共变更 19 格。301 桌面从 y=3 移至 y=5，礼堂 y=13 和 15 的 x=37–39、44–46 开放，(69,21)、(73,32)、(71,44) 改为阻挡。

**本地自动化证据**

- 按顺序执行 `python -B backend/scripts/generate_tsinghua_grid_v1.py`、`python -B scripts/build_hana_skin.py --full` 和 `python -B scripts/check_tsinghua_furniture.py --full`。无授权素材时省略 Hana 构建，检查器明确跳过像素项。几何验证检查真实图层和人物表、绘制记录与使用区，按 Alpha ≥ 128 取 26 套人物、104 个四向静止帧，另检 728 个行走帧的脚底基线。座位最大绝对误差 X 2.0、Y 1.1 世界像素，横床与纵床均为 X 2.0、Y 2.6。普通椅 X 限 3，其余限 5。无角色显示补偿。
- 后端 319 通过，19 跳过。未启用独立 PostgreSQL / Redis 集成测试，含真实存档持久化。301、礼堂与食堂满员后再加一人仍能按负载落位。离开、进入、相邻座位间、到期未结算时改道及同目标重复移动均通过。
- 前端类型检查、50 项测试与生产构建通过。用 15 条本地领域事件对照后端投影、暂停刷新和前端零 LLM 回放，17 人 × 12 时点共 204 条样本，最大坐标差 0，地点、朝向差异 0。新运行有无快照的可见状态等价回归通过。默认皮肤验证降级入口，像素验收限 Hana。
- Chrome 本地加载真实 CampusMap 和 Phaser，使用拦截的静态地图响应、规则开局、领域事件及分批构造的全槽位场景。覆盖 1280×720、1440×900、宽屏与专注地图，核对画布尺寸、DOM 锚点、朝向、满座、进出及改道、对话、暂停刷新、断线与回放跳转。修正容器切换时 Phaser 沿用旧画布尺寸的问题。40 个不同请求路径，零资源或控制台错误。未连接远端、真实模型或在线服务。
- 项目负责人确认本阶段收官。后续视觉回归重点检查 302 横床枕头方向、双人侧沙发分座、桌沿与坐垫透视、湖畔长椅和满座进出，以及暂停刷新、回放跳转后四种视图中的人物、名牌和气泡位置。商业原图和派生画面仅限授权环境。
