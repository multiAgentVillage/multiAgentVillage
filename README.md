# 校园涌现：多智能体仿真沙盒

基于 [总体架构计划书 2.1](docs/project-plan-v2.md) 与 [v3 冻结技术契约](docs/v3-contracts.md) 构建的多智能体校园仿真 Monorepo 工程。前端采用 React 19、TypeScript、Vite、Phaser 3、Ant Design、TanStack Query 与 Zustand；后端采用 FastAPI、Pydantic v2、SQLAlchemy 2.0 asyncio、asyncpg、Alembic、redis-py asyncio 及 OpenAI 兼容 LLM / Embedding 网关。

## v4.1 课程交付

[打开公网工作台](https://62.234.148.122:8080/) · [交付报告 PDF](deliverables/v4.1/report.pdf) · [可编辑 Word](deliverables/v4.1/report.docx) · [测试附件](deliverables/v4.1/test-evidence.zip)

访客可以直接查看 [25 人校园小镇](https://62.234.148.122:8080/#replay/fbba6ad2-5340-4930-a315-e4b7f778ee58) 和 [清华园惊喜生日会](https://62.234.148.122:8080/#replay/aff52541-d89f-4108-8865-5c79cad2bf27)。管理员和助教从主菜单的「管理员登录」进入，网页密码单独提供。助教默认仅能运行纯规则实验，不能删除共享存档。

本次交付基于应用提交 [709389a](https://github.com/multiAgentVillage/multiAgentVillage/commit/709389a65d12c275d61cd8f0e122a5a32b70aed2)，包含历史回放、清华园日程、智能体记忆、动态物体与独立玩家。部署和验收资料见 [交付索引](deliverables/v4.1/) 与 [课程服务器 HTTPS 网关](deploy/public-8080/)。

## 核心文档导航

- **v4.1 管理员登录与助教权限**：[账号初始化、每局模型限额、删除权限、HTTPS 部署与验收](docs/v4.1-web-auth.md)。本机默认沿用开发模式，公开部署可写工作台前须启用认证。

- **路线图与分阶段验收记录**：[docs/current-roadmap.md](docs/current-roadmap.md)
- **v4 阶段规划（Stage 5 → Stage 10）**：[GitHub Roadmap #8](https://github.com/multiAgentVillage/multiAgentVillage/issues/8)
- **v3 冻结技术契约（地图、动作/事件、感知记忆、Prompt、动态日程与 25 人并发）**：[docs/v3-contracts.md](docs/v3-contracts.md)
- **项目级开发与协作红线**：[AGENTS.md](AGENTS.md)
- **DeepSeek 混合仿真体验指南**：[docs/deepseek-quickstart.md](docs/deepseek-quickstart.md)
- **第三方与原创素材合规台账**：[docs/THIRD_PARTY_ASSETS.md](docs/THIRD_PARTY_ASSETS.md)
- **架构建模与汇报材料**：[UML-v3 建模图集（PDF）](docs/uml-v3/agent小镇-UML建模图集-v3.pdf) · [计划书 2.1](docs/project-plan-v2.md) · [UML-v2 立项基线](docs/uml-v2/README.md) · [汇报材料](deliverables/README.md)
- **历史阶段归档（W1/W2 存证，不再约束新开发）**：[docs/archive/README.md](docs/archive/README.md)

---

## 项目演进与已实现能力

### 1. v3 启动前已完成的工程与规则基线（W1 + W2）

在启动 v3 五个演进阶段之前，项目已按 [计划书 2.1](docs/project-plan-v2.md) 建成稳定的底层架构与纯规则运行闭环（历史过程文档与验收存证见 [docs/archive/](docs/archive/README.md)）：

| 前期阶段 | 状态 | 核心交付物 |
| --- | --- | --- |
| **W1 基础底座与纵向闭环**（原第一～三阶段） | ✅ 已完成 | Monorepo 工程与六服务 Docker Compose 拓扑（`frontend`、`api`、`runtime`、`cognition`、`postgres`、`redis`）；Alembic 基线与 14 张 PostgreSQL 核心业务表（`0001_baseline` → `0002_core_schema`）；「发布活动通知」全链路（`SimulationFacade → CommandInbox → CommandProcessor → World → events + outbox → Redis Streams` 双消费组）、角色观察记忆落库、WebSocket 推送、按 `seq` 补拉事件时间线及前后端健康检查 |
| **W2 规则运行与工作台闭环**（`schema_version=2`） | ✅ 已完成 | 增量迁移 `0003_w2_runtime` 与实验/运行幂等创建；完整生命周期状态机（`DRAFT → READY → RUNNING ↔ PAUSED → FINISHED / FAILED`）及重启安全恢复至 `PAUSED`；`Scheduler` 仿真时钟推进与动作到期结算、路线 `segments` 插值与中途改道、`RuleDecisionStrategy` 静态日程触发、消费组独立 PG 补偿机制，以及前端实验模板编辑器与规则工作台 |

### 2. v3 演进阶段（Stage 0 → Stage 4 全部已完成）

在上述 W1/W2 基线之上，项目按 [当前开发路线图](docs/current-roadmap.md) 完成了全部 6 个 v3 里程碑，实现“大格子地图 + 像素游戏引擎 + 真实大模型认知、动态日程与 25 人并发稳态运行”的完整涌现闭环：

| 阶段 | 状态 | 核心交付物 |
| --- | --- | --- |
| **Stage 0** | ✅ 已完成 | v3 契约冻结、历史 W1/W2 归档与唯一真源文档体系收口 |
| **Stage 1** | ✅ 已完成 | `60×40` 原创格子地图（`campus-grid-v1`，6 功能区 / 11 区域 / 26 交互点）、确定性正交 A\* 寻路、`MOVE` / `TALK`（双层并发锁与 25s 回合租约） / 定时 `WAIT` & `JOIN_ACTIVITY`、地点环境痕迹、迁移 `0004_v3_interaction` |
| **Stage 2** | ✅ 已完成 | Phaser 3 地图引擎（独立异步拆包）、原创像素地图与四向行走精灵、相机缩放/拖拽/跟随与宽屏展开、纯文本防 XSS 对话气泡与活动徽章、低缩放防遮挡紧凑名牌、暂停/刷新零跳变冻结与朝向还原 |
| **Stage 3** | ✅ 已完成 | OpenAI 兼容 Chat LLM 与可插拔 Embedding 混合语义检索（超时/关闭自动降级 `topic_overlap`）、防穿墙局部视野感知与相遇冷却、统一强 JSON 决策与记忆重要度个性重评、并发决策任务池（60s 租约 + 孤儿回收）、按请求原子预算预留与规则兜底、`demo8_hybrid`（6 核心 + 2 背景）预设、迁移 `0005_memory_embeddings` |
| **Stage 3.5** | ✅ 已完成 | 零新增迁移实现核心角色运行期动态日程（两阶段批量规划 + 实时增改删 + `min_remaining=2` 预算保护）、非 `TALK` 动作中途到点唤醒、3 条对话结束路径双端平等唤醒与双向冷却、前端工作台角色「后续日程」只读面板 |
| **Stage 4** | ✅ 已完成 | 零新增迁移实现 25 人规模化与稳态优化：`CampusWorld` 显式脏标 + 增量脏写与 `DISTINCT ON` 聚合、`is_broadcast` 全体广播防预算雪崩、Worker 与 LLM 并发信号量解耦、`town25`（8 核心 + 17 背景、25 套独立像素精灵）预设、只读 `GET /runs/{run_id}/metrics` 与前端观测卡、25 人搜索/筛选/跟随与 1000 条滑动事件窗口、`scripts/soak_test_25.py` 11 分钟 DeepSeek 实盘压测全绿 |

### 3. 下一阶段规划（v4 演进路线：Stage 5 → Stage 10）

团队讨论确定的后续施工日志与任务拆解已统一挂在 GitHub Issues（详见置顶总览 [Roadmap #8](https://github.com/multiAgentVillage/multiAgentVillage/issues/8)）：

- [#2](https://github.com/multiAgentVillage/multiAgentVillage/issues/2) **Stage 5**：过往仿真存档管理与零 LLM 全过程回放
- [#3](https://github.com/multiAgentVillage/multiAgentVillage/issues/3) **Stage 6**：清华园风格地图、可爱像素角色与前端遮挡治理
- [#4](https://github.com/multiAgentVillage/multiAgentVillage/issues/4) **Stage 7**：24 小时现实时间映射、昼夜天色变化与人类真实作息
- [#5](https://github.com/multiAgentVillage/multiAgentVillage/issues/5) **Stage 8**：世界物体系统与用户高自由度动态投放
- [#6](https://github.com/multiAgentVillage/multiAgentVillage/issues/6) **Stage 9**：玩家角色第一人称扮演与人机深度互动
- [#7](https://github.com/multiAgentVillage/multiAgentVillage/issues/7) **Stage 10**：强推理记忆升级与“寻找凶手 / 栽赃”互动剧本

> **向后兼容**：完整保留 `schema_version=1`（历史演示）与 `schema_version=2`（W2 规则运行）的读取与运行兼容。

---

## 仓库目录与架构边界

```text
.
├── backend/
│   ├── app/
│   │   ├── api/                 # HTTP 路由（实验、工作台、地图/模板、健康检查）与 WebSocket
│   │   ├── application/         # SimulationFacade、CommandProcessor、DecisionService、查询视图
│   │   ├── assets/              # 静态地图清单（maps/campus-grid-v1/manifest.json）
│   │   ├── domain/              # CampusWorld、寻路、动作/日程/规则领域逻辑（零基础设施依赖）
│   │   ├── cognition/           # LLM 决策策略、统一 Prompt、感知、混合记忆检索、观察者
│   │   ├── ports/               # ModelGateway、Embedding 与仓储抽象协议
│   │   ├── infrastructure/
│   │   │   ├── postgres/        # SQLAlchemy ORM（14 表）、仓储、预算协调器、任务队列
│   │   │   ├── redis/           # Redis Streams 连接与消费组
│   │   │   ├── providers/       # OpenAI 兼容 LLM / Embedding 适配器
│   │   │   └── realtime.py
│   │   ├── workers/             # runtime（命令执行与时钟）、outbox、cognition（并发认知）入口
│   │   └── bootstrap.py         # 配置读取、依赖装配与优雅退出
│   ├── alembic/                 # 增量迁移链：0001_baseline → 0005_memory_embeddings
│   ├── tests/                   # 离线单元测试 + 可选真实 PG/Redis 持久化回归套件
│   ├── pyproject.toml
│   └── Dockerfile
├── frontend/
│   ├── public/                  # 原创合规像素资产（maps/campus-grid-v1、sprites/*.png）
│   ├── src/
│   │   ├── api/                 # 类型化 HTTP / WebSocket 客户端
│   │   └── features/workbench/  # 实验编辑器、Phaser 3 地图引擎（map/）、工作台、日程与记忆面板
│   ├── tests/                   # 前端核心逻辑单元测试
│   ├── package.json
│   └── Dockerfile
├── docs/                        # 路线图、v3 契约、DeepSeek 指南、计划书、UML-v2/v3 与历史归档
├── scripts/                     # DeepSeek 联调脚本与 25 人稳态压测脚本（soak_test_25.py）
├── AGENTS.md                    # 项目级架构红线与开发规范
├── .env.example
└── docker-compose.yml
```

### 核心架构红线
1. **领域层纯净性**：`backend/app/domain/` 严禁导入 `fastapi`、`sqlalchemy`、`redis`、`asyncpg`、`openai`、`anthropic` 或 `app.infrastructure`。
2. **单一权威写入边界**：所有世界状态变更（移动、对话、停留活动、动态日程、环境状态、生命周期与时钟推进）统一经 `CommandProcessor → CampusWorld → UnitOfWork`（持 `runs` 行排他锁）原子提交，同事务写入 `events` 与 `outbox`。
3. **外部 I/O 置于事务之外**：大模型 API 请求与 Redis 读写绝不持有数据库世界锁；调用前按短事务原子预留预算，失败自动记账并回退 `RuleDecisionStrategy`。
4. **前端只读与安全冻结**：Phaser 渲染层仅消费后端权威状态与事件做插值；进入 `PAUSED`/`FINISHED`/`FAILED` 或断线时立即冻结动画与时钟；所有模型文本严格按纯文本渲染（防 XSS）；模型密钥仅存后端 `.env`，严禁通过 `VITE_*` 暴露。

---

## 快速启动（Docker Compose）

前置依赖：已运行的 Docker Engine 或 Docker Desktop（Linux 容器模式）与 Docker Compose v2.24+。所有命令均在仓库根目录执行。

### 1. 准备环境配置

首次启动时复制 `.env.example` 为 `.env`（`.env` 已被 `.gitignore` 忽略，切勿提交真实密钥）：

```powershell
# PowerShell
Copy-Item .env.example .env
```

```bash
# Bash
cp .env.example .env
```

- **零费用纯规则体验**：保持默认 `LLM_ENABLED=false` 即可直接启动，系统无需任何 API 密钥即可运行 `rule` 模式或自动回退规则决策。
- **开启真实 LLM 混合仿真（如 DeepSeek）**：在 `.env` 中设置 `LLM_ENABLED=true` 并填入 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL`（完整配置与防闲置扣费建议见 [DeepSeek 快速体验指南](docs/deepseek-quickstart.md)）。

### 2. 校验配置、构建并启动

```bash
docker compose config --quiet
docker compose up --build -d --wait
docker compose ps
docker compose logs --tail=100 api runtime cognition
```

### 3. 浏览器操作流程

打开 [校园工作台](http://localhost:5173)：

1. **选择实验模板**：
   - 点击 **「打开 25 人校园小镇预设（town25）」**：加载 `town25`（`60×40` 校园格子地图，`8 core + 17 background` 分层角色、25 套独立像素外观，默认覆盖全部 26 个交互点，适合 25 人并发演示与长稳运行）。
   - 点击 **「打开 v3 智能体混合预设（8人）」**：加载 `demo8_hybrid`（`6 core + 2 background`，内置信息差与活动线索，开启 `LLM_ENABLED=true` 时可快速体验并发对话、记忆重要度重评与自主日程规划）。
   - 或点击 **「打开 v3 格子地图模板」** / **「打开 W2 校园模板」**，在「决策模式」中切换 `hybrid`（混合模型）或 `rule`（纯规则、零模型消耗）。
2. **创建并启动运行**：点击 **「保存实验」→「创建运行」**，在运行页点击 **「校验配置」→「启动运行」**。
3. **观察仿真与交互**：
   - **地图与 25 人管理**：支持滚轮缩放、鼠标拖拽、宽屏展开与低缩放名牌控制；右侧「校园角色」支持姓名/地点搜索、核心/背景/状态筛选与定高滚动，点击角色可联动切换镜头跟随。
   - **角色详情、观测与动态日程**：点击任意角色可查看当前目标、上一次决策、**「后续日程」**及**「观察记忆」**（含 `重要度 X/10`）；工作台可展开**「运行观测」**卡片实时查看模型延迟 P95、Token、规则回退与 Redis `pending/lag`。
   - **控制与通知**：点击 **「暂停」/「继续」**（暂停后刷新页面坐标与朝向保持零跳变冻结）、**「停止」**，或在运行中发送全体广播（背景角色记记忆且 0 模型消耗）或定向多选通知观察角色响应。
4. **旧运行兼容演示**：如需写入历史 `schema_version=1` 演示运行，可执行 `docker compose exec -T api python -m app.seed` 创建或复用 `demo-campus-run`。

### 默认访问地址

| 入口 | 地址 | 说明 |
| --- | --- | --- |
| 前端工作台 | http://localhost:5173 | 实验配置、Phaser 3 地图、日程/记忆面板与事件时间线 |
| API 文档 | http://localhost:8000/docs | FastAPI OpenAPI 文档（含 `/maps`、`/templates/campus-v3`、`/runs/{run_id}/metrics` 等） |
| API 存活检查 | http://localhost:8000/health/live | 进程存活探针 |
| API 就绪检查 | http://localhost:8000/health/ready | 实际检测 PostgreSQL 与 Redis，失败返回 `503` |
| 前端代理检查 | http://localhost:5173/api/health/ready | 验证 浏览器 → Nginx → API 代理链路 |

若修改了 `.env` 中的端口配置，请同步调整上述地址。

---

## 六服务拓扑与数据库迁移

| 服务 | 镜像/入口 | 职责 |
| --- | --- | --- |
| `frontend` | Vite 构建产物 + Nginx | 提供静态页面与像素地图资产，代理 `/api/` 与 `/ws/` |
| `api` | 共享后端镜像，`app.api.main:app` | 启动前执行 `alembic upgrade head`，提供 HTTP/WebSocket 与 `display` 组消费 |
| `runtime` | 同一后端镜像，`python -m app.workers.runtime` | 消费命令队列、推进仿真时钟、原子提交事件并发布 Outbox |
| `cognition` | 同一后端镜像，`python -m app.workers.cognition` | 视野感知、记忆检索与写入、并发 LLM/规则决策池、动态日程唤醒与 PG 补偿 |
| `postgres` | PostgreSQL 17 | 唯一持久化事实源（14 张业务表），供三个后端进程共享 |
| `redis` | Redis 7.4（AOF 持久化） | Redis Streams 事件分发（`display` / `cognition` 双消费组） |

- `api` 是后端镜像的唯一构建与迁移入口，`runtime` 和 `cognition` 复用相同的 `BACKEND_IMAGE`。
- **增量迁移链（当前 head：`0005_memory_embeddings`）**：
  - `0001_baseline` → `0002_core_schema`（14 张核心表）→ `0003_w2_runtime`（W2 事件约束与幂等字段）→ `0004_v3_interaction`（v3 世界动作与交互约束）→ `0005_memory_embeddings`（`memories.embedding` JSONB 与 `embedding_model`）。
  - Stage 3.5 与 Stage 4 均实现**零迁移扩展**（head 维持 `0005_memory_embeddings`）。已发布的 `0001`–`0005` 迁移禁止修改，后续表结构演进须新增 `0006_*` 并通过 `alembic check` 核验。

---

## 环境变量说明

根目录 `.env` 由 Docker Compose 读取并注入后端容器；以下配置均与 [.env.example](.env.example) 保持一致：

| 分类 | 配置项 | 说明 |
| --- | --- | --- |
| 基础与端口 | `COMPOSE_PROJECT_NAME`、`BACKEND_IMAGE`、`APP_ENV`、`BIND_ADDRESS`、`FRONTEND_PORT`、`API_PORT`、`POSTGRES_PUBLISHED_PORT`、`REDIS_PUBLISHED_PORT` | 项目名、共享镜像标签、宿主机监听地址与端口映射 |
| 数据与队列 | `POSTGRES_HOST/PORT/USER/PASSWORD/DB`、`DATABASE_URL`、`REDIS_URL` | PostgreSQL 与 Redis 连接；`DATABASE_URL` 留空时由 `POSTGRES_*` 自动拼装 |
| Worker 与吞吐调优 | `WORKER_POLL_INTERVAL_SECONDS`、`EVENT_STREAM`、`CONSUMER_RETRY_IDLE_MS`、`CONSUMER_RECONCILE_INTERVAL_SECONDS`、`DB_POOL_SIZE`、`DB_MAX_OVERFLOW`、`SCHEDULER_COMMAND_BATCH_SIZE`、`OUTBOX_BATCH_SIZE`、`STREAM_CONSUME_BATCH_SIZE` | 轮询间隔、事件 Stream、pending 回收与 PG 补偿周期，以及 25 人并发所需的连接池与批处理吞吐参数 |
| LLM 网关（仅后端） | `LLM_ENABLED`、`LLM_PROVIDER`、`LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL`、`LLM_TIMEOUT_SECONDS`、`LLM_MAX_RETRIES`、`LLM_MAX_CONCURRENCY`、`DECISION_WORKER_CONCURRENCY`、`DECISION_JOB_LEASE_SECONDS` | OpenAI 兼容 Chat LLM 接入、LLM 并发信号量（默认 `8`）、解耦的 Worker 在途并发池与决策任务长租约（默认 `60s`） |
| Embedding（可选） | `EMBEDDING_ENABLED`、`EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY`、`EMBEDDING_MODEL`、`EMBEDDING_TIMEOUT_SECONDS`、`EMBEDDING_BATCH_MAX_TEXTS` | 可插拔向量语义检索（默认关闭，关闭或超时时自动无感降级为 `topic_overlap`） |
| 前端开发代理 | `VITE_PROXY_TARGET` | 仅本机 `npm run dev` 使用（默认 `http://127.0.0.1:8000`）；生产环境由 Nginx 代理 `/api` 与 `/ws` |

---

## 本机开发与自动化验证

本机开发需安装 **Python 3.12+** 与 **Node.js 22.12+**。

### 启动基础依赖与本地服务

```bash
docker compose up -d --wait postgres redis
python -m venv .venv
```

后端（PowerShell，从仓库根目录）：

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".\backend[dev]"
$env:POSTGRES_HOST = '127.0.0.1'
$env:POSTGRES_PORT = '5432'
$env:REDIS_URL = 'redis://127.0.0.1:6379/0'
$env:DATABASE_URL = ''
Set-Location backend
..\.venv\Scripts\python.exe -m alembic upgrade head
..\.venv\Scripts\python.exe -m uvicorn app.api.main:app --reload --host 127.0.0.1 --port 8000
```

另开终端可在 `backend/` 下分别启动 `python -m app.workers.runtime` 与 `python -m app.workers.cognition`。

前端（另开终端）：

```bash
cd frontend
npm ci
npm run dev
```

### 必跑验证命令

```powershell
# 后端单元测试（在仓库根目录执行；如启用真实 PG/Redis 持久化套件，须设置 RUN_POSTGRES_TESTS=1 / RUN_REDIS_TESTS=1 并指向库名含 test 的独立测试库）
.\.venv\Scripts\python.exe -m pytest backend/tests -q
```

```bash
# 前端类型检查、单元测试与生产构建
cd frontend
npm run typecheck
npm test
npm run build
```

> 如修改了 [docs/project-plan-v2.md](docs/project-plan-v2.md)，须运行 `python docs/uml-v2/build_plan_v2.py` 确认文档无断链。

---

## 镜像更新与停止

仅更新后端代码且 PostgreSQL 和 Redis 已运行时，可以只构建一次后端镜像，再更新使用它的三个服务。先确认没有需要保留的运行中仿真。

```bash
docker compose --progress plain build api
docker compose up -d --no-build --no-deps --wait api runtime cognition
```

使用同一台机器上的同一个 BuildKit 构建器时，单独修改 `backend/app/` 或 `backend/tests/` 应让 `pip install` 步骤显示 `CACHED`。首次构建、基础镜像更新、修改 `backend/pyproject.toml` 或切换包源时，依赖层可能需要重建。此时 pip 可复用构建器保存的下载缓存。清理构建缓存或换机器后可能需要重新下载。

如需指定公开的 PyPI 镜像，在部署机的 `.env` 中固定 `BACKEND_PIP_INDEX_URL`。留空使用默认包源。构建参数可能出现在镜像历史中，请勿填写带有凭据的地址。

更新整个项目时运行以下命令。

```bash
docker compose up --build -d --wait
```

停止服务时运行以下命令。

```bash
docker compose down
```

`docker compose down` 会保留 PostgreSQL 与 Redis 命名卷；仅在需要彻底清空本地数据时使用 `docker compose down --volumes`。

各阶段的完整验收数据（Stage 1 – Stage 4 双层自动化、11 分钟 25 人压测与联调记录）请查看 [docs/current-roadmap.md](docs/current-roadmap.md)；早期 W1/W2 历史验证证据已归档于 [docs/archive/README.md](docs/archive/README.md)；后续 Stage 5 – Stage 10 规划请追踪 [GitHub Roadmap #8](https://github.com/multiAgentVillage/multiAgentVillage/issues/8)。
