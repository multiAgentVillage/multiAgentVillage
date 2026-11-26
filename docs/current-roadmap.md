# 校园涌现：当前开发路线图（v3 演进真源）

> **本文档与 [v3 冻结技术契约](v3-contracts.md) 是当前项目开发的唯一权威依据。**
> 历史阶段文档已归档至 [docs/archive/](archive/README.md)，仅供复盘与答辩存证，不再约束当前实现。
> 原始系统分层与 UML 设计基线保留在 [project-plan-v2.md](project-plan-v2.md) 与 [uml-v2/](uml-v2/README.md)。

---

## 1. 当前基线（已完成，严禁回退）

项目当前处于 **W2 规则闭环已验收** 状态，保留六服务 Docker Compose 拓扑（`frontend`、`api`、`runtime`、`cognition`、`postgres`、`redis`）与 14 张 PostgreSQL 业务表（迁移 head：`0003_w2_runtime`）：

- 完整的权威写入链：`SimulationFacade → CommandInbox → CommandProcessor → CampusWorld（runs 行锁 + UnitOfWork）→ events + outbox`。
- 完整生命周期状态机：`DRAFT → READY → RUNNING ↔ PAUSED → FINISHED / FAILED`，支持重启统一恢复至 `PAUSED` 与幂等无变化回执。
- 确定性路线移动（`segments` + 仿真时间插值）、中途转向（`replaces_action_id`）、到期 `CompleteAction`、Outbox 顺序发布、Redis Streams 双消费组（`display` / `cognition`）与 PG 独立补偿。
- 历史演示运行（`schema_version=1`）与 W2 规则运行（`schema_version=2`）继续保持向后只读/运行兼容。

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
4. **不可原地修改历史迁移**：禁止修改已发布的 `0001_baseline.py`、`0002_core_schema.py`、`0003_w2_runtime.py`；数据库变更只能新增 `0004_*` 及后续迁移，并通过 `alembic check`。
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

为消除“空间模型重写”和“Worker 并发重写”两类返工，目标 4 拆分为 `4A`（空间底座）与 `4B`（游戏渲染引擎），目标 5 拆分为 `5A`（LLM 必备并发底座）与 `5B`（25 人规模化优化），按以下 5 个阶段严格推进：

| 阶段 | 包含目标 | 推荐协作/编排模式 | 核心交付物 | 量化过关门槛（DoD） |
| --- | --- | --- | --- | --- |
| **Stage 0** | 契约冻结与文档收口 | Orchestrator | 历史文档归档、[current-roadmap.md](current-roadmap.md)、[v3-contracts.md](v3-contracts.md)、[THIRD_PARTY_ASSETS.md](THIRD_PARTY_ASSETS.md)、`AGENTS.md` | 零业务代码改动；原有后端本地测试、前端类型检查/单测及 `build_plan_v2.py` 全通过 |
| **Stage 1** | `4A` 空间底座 + `2` 世界动作完备化 | Orchestrator + `/plan` | 静态合规 Tiled 地图资产（含碰撞与 `arena` 网格）、`schema_version=3`、确定性 A\* 寻路（输出 `segments`）、`CampusWorld` 完整支持 `TALK`/自由 `MOVE`/定时停留活动/环境 `notes`、迁移 `0004_v3_interaction` | **全程零 LLM 调用**；新增领域与真实 PG 测试通过：A\* 不穿墙、`TALK` 同区域校验与并发占用拒绝、`ActionCompleted` 与暂停/停止冻结 100% 通过，旧 v1/v2 回归全绿 |
| **Stage 2** | `4B` 前端游戏引擎与气泡展示 | `/teamwork`（Swarm 并行）+ `/browser` 验收 | Phaser 3 / PixiJS 替换 `CampusMap` 渲染层、四向行走动画、头顶 Emoji、对话气泡（纯文本/防遮挡）、相机缩放与拖拽 | 用 W2/v3 规则日程 + Mock 对话事件跑通真实浏览器：角色沿格子道路丝滑行走不穿墙；**暂停/断线瞬间冻结**，刷新恢复无坐标跳变 |
| **Stage 3** | `1` 模型/感知/记忆 + `5A` 并发 Worker + `3` 统一 Prompt | Orchestrator + `/plan` + `/goal` | 真实 OpenAI 兼容 `ProviderAdapter`、`RuleJobWorker` 异步并发池 + 60s 租约、`vision_r` + 同 `arena` 感知与冷却、Top-K 记忆检索、强 JSON 统一 Prompt、规则兜底 | 用 **4–8 个角色**在真实格子地图跑通完整闭环：相遇 → 2–4 轮真实对话气泡 → 接收方受消息影响改道移动；断网/超时/超预算自动降级规则且不崩溃 |
| **Stage 4** | `5B` 25 人并发优化与稳态压测 | `run_workflow`（批量角色包与多维审计）+ `/boost` | `PostgresWorldRepository` 脏写优化、25 人分层角色包（6–8 核心 + 17–19 背景）、前端 25 人搜索列表与镜头跟随、预算与限流校准 | 25 人连续运行 10–15 分钟无死锁、无积压雪崩；Redis `pending/lag` 归零、多组并发对话与移动正常、模型调用/降级指标可观测 |

> **后续演进预留（Stage 4 之后）**：历史快照与只读回放（U07 Memento / `ReplayService`）、地点动态关闭（`CloseLocation`）与活动改期（`ChangeActivityTime`）均直接兼容本路线图与 [v3 冻结技术契约](v3-contracts.md)，无需改动空间或动作基础契约。
