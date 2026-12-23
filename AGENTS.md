# 项目级开发规范（AGENTS.md）

本文件适用于整个仓库根目录及其所有子目录。任何人类开发者、单 Agent、Swarm Worker 或 Workflow Agent 在规划、修改或审查代码前均须遵守以下规则。

## 1. 唯一真源与文档边界

- **当前唯一开发真源**：
  - 路线图与分阶段验收标准：`docs/current-roadmap.md`
  - v3 冻结技术契约（格子地图、世界动作、感知记忆、Prompt 与 25 人并发，已完成冻结）：`docs/v3-contracts.md`
  - v4 演进技术契约（全局不变量与 Stage 5–10 滚动冻结契约）：`docs/v4-contracts.md`
  - 第三方素材登记：`docs/THIRD_PARTY_ASSETS.md`
  - 基础架构与 UML 参考：`docs/project-plan-v2.md`、`docs/uml-v3/`（当前 v3 核心图集）与 `docs/uml-v2/`（立项基线）
- **忽略历史归档约束**：`docs/archive/` 仅保存 W1、W2 及旧版 ABC 分工的历史记录与验收证据。**禁止遵循 `docs/archive/` 中的已废止限制**（如旧 ABC 文件隔离禁令、固定 5 地点/8 角色上限、禁止调用模型、禁止引入游戏引擎）。

## 2. 不可破坏的架构红线

1. **领域层纯净性**：`backend/app/domain/` 严禁导入 `fastapi`、`sqlalchemy`、`redis`、`asyncpg`、`openai`、`anthropic` 或 `app.infrastructure`。
2. **单一权威写入边界**：所有世界状态变更（移动、对话、停留活动、环境状态、生命周期、时钟推进）必须经由 `CommandProcessor` + `CampusWorld` + `UnitOfWork`（持 `runs` 行排他锁）原子提交，同事务写 `events` 与 `outbox`。`cognition` Worker、HTTP 路由与前端严禁直接写权威世界表。
3. **外部 I/O 置于世界事务之外**：大模型 API 请求与 Redis 发布/消费严禁持有数据库世界锁；调用模型前须先在短事务内做预算预留，失败记录 `model_calls` 并自动回退 `RuleDecisionStrategy`。
4. **数据库迁移规范**：禁止修改已发布的 `0001_baseline.py`、`0002_core_schema.py`、`0003_w2_runtime.py`、`0004_v3_interaction.py`、`0005_memory_embeddings.py`。数据库结构或 CHECK 约束变更必须通过新增 `0006_*` 及后续增量迁移完成，并用 `alembic check` 核验。
5. **向后兼容**：必须保留历史 `schema_version=1` 与 `schema_version=2` 运行的读取或运行兼容性，不得破坏或改写旧运行快照。
6. **大地图资产外置**：格子地图瓦片与碰撞矩阵通过 `map_id` 从静态资产加载，禁止将完整瓦片网格塞入 `runs.config_snapshot` 或高频轮询的 `RunView` HTTP 响应。
7. **前端只读、冻结与安全**：前端渲染引擎（Phaser/PixiJS）仅消费后端权威状态与事件做平滑插值；运行处于 `PAUSED`、`FINISHED`、`FAILED` 或断线时必须立刻冻结动画与显示时钟。模型生成的对话与文本必须按纯文本渲染，禁止注入 HTML。
8. **密钥与版权合规**：服务器模型密钥仅存后端环境变量。仅 §4.2 已授权的个人密钥允许从同源遮蔽输入短暂提交至 API 进程内存，禁止持久化、回显或进入事件/快照，严禁通过 `VITE_*` 暴露给前端或写入日志。禁止将斯坦福原仓库的第三方商业像素素材（CuteRPG / LimeZu / Pipoya）直接放入公开仓库，所有新增第三方素材须登记到 `docs/THIRD_PARTY_ASSETS.md`。

## 3. 协作与验收门禁

- **阶段顺序**：严格遵循 `docs/current-roadmap.md` 定义的 `Stage 0 → Stage 1 (4A+2) → Stage 2 (4B) → Stage 3 (1+5A+3) → Stage 3.5 (动态日程规划 + 平等唤醒) → Stage 4 (5B) → Stage 5 (存档与零 LLM 回放) → Stage 6 (清华园地图/角色与前端治理) → Stage 6.1 (家具与通行) → Stage 7 (24h 时间/昼夜与作息) → Stage 7.1 (清华园工作台与个人模型会话) → Stage 10A (多轮认知、长期记忆与自主反思) → Stage 8 (世界物体) → Stage 9 (玩家化身) → Stage 10B (悬疑剧场)`，每阶段通过对应 DoD 再进入下一阶段；进入每个 v4 阶段施工前，须先通过 `/grill-me` → `/plan` 冻结 `docs/v4-contracts.md` 对应章节。
- **多 Agent 并行约定**：使用 `/teamwork`（Swarm）或 `run_workflow` 并行修改代码时，每个 Worker 必须明确文件归属边界，不得擅自修改未授权的共享契约文件。
- **必跑验证命令**：
  - 后端：`.\.venv\Scripts\python.exe -m pytest backend/tests -q`（如启用真实 PG/Redis 测试须指向库名含 `test` 的独立测试库，明确区分通过与跳过项）。
    - **Windows 沙盒运行说明**：本机 Windows 环境下，包含 `async` / `TestClient` 用例的后端全量测试会因 Windows 沙盒拦截 Python `asyncio` loopback `socketpair` 而静默挂起；遇到此类挂起（或运行含异步用例的后端全量套件时）切勿在沙盒内死等，应直接请求在沙盒外运行（`BypassSandbox: true`），或在 Docker 后端容器内执行。
  - 前端：`cd frontend && npm run typecheck && npm test && npm run build`。
  - 如修改了 `docs/project-plan-v2.md`，须运行 `python docs/uml-v2/build_plan_v2.py` 确认无断链。
