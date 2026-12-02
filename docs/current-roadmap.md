# 校园涌现：当前开发路线图（v3 演进真源）

> **本文档与 [v3 冻结技术契约](v3-contracts.md) 是当前项目开发的唯一权威依据。**
> 历史阶段文档已归档至 [docs/archive/](archive/README.md)，仅供复盘与答辩存证，不再约束当前实现。
> 原始系统分层与 UML 设计基线保留在 [project-plan-v2.md](project-plan-v2.md) 与 [uml-v2/](uml-v2/README.md)。

---

## 1. 当前基线（已完成，严禁回退）

项目当前处于 **Stage 3.5（动态日程规划 + 任意事件平等唤醒闭环）已验收** 状态，保留六服务 Docker Compose 拓扑（`frontend`、`api`、`runtime`、`cognition`、`postgres`、`redis`）与 14 张 PostgreSQL 业务表（迁移 head 维持 `0005_memory_embeddings`，零新增迁移/零新增枚举）：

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
6. **密钥与素材合规**：模型密钥仅放后端 `.env`，严禁通过 `VITE_*` 暴露；第三方美术素材必须合规并登记至 [THIRD_PARTY_ASSETS.md](THIRD_PARTY_ASSETS.md)。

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
| **Stage 4** | ⏳ 待开始 | `5B` 25 人并发优化与稳态压测 | `run_workflow`（批量角色包与多维审计）+ `/boost` | `PostgresWorldRepository` 脏写优化、25 人分层角色包（6–8 核心 + 17–19 背景）、前端 25 人搜索列表与镜头跟随、预算与限流校准 | 25 人连续运行 10–15 分钟无死锁、无积压雪崩；Redis `pending/lag` 归零、多组并发对话与移动正常、模型调用/降级指标可观测 |

> **后续演进预留（Stage 4 之后）**：历史快照与只读回放（U07 Memento / `ReplayService`）、地点动态关闭（`CloseLocation`）与活动改期（`ChangeActivityTime`）均直接兼容本路线图与 [v3 冻结技术契约](v3-contracts.md)，无需改动空间或动作基础契约。
