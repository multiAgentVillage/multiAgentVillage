# 校园涌现：多智能体仿真沙盒

基于[计划书2.1](docs/project-plan-v2.md)的Monorepo工程，已完成基础环境、数据契约和第三阶段“发布活动通知”纵向闭环。前端采用React、TypeScript、Vite、Ant Design、TanStack Query和Zustand；后端采用FastAPI、Pydantic v2、SQLAlchemy 2.0 asyncio、asyncpg、Alembic和redis-py asyncio。

当前版本提供 W2 规则工作台，并已冻结面向“格子地图 + 斯坦福完整动作 + 统一 Prompt + 25 人并发”的 v3 演进契约。

**当前唯一开发依据（请优先阅读）：**
- 路线图、红线与分阶段验收标准：[当前开发路线图](docs/current-roadmap.md)
- v3 冻结技术契约（静态地图、动作/事件、感知记忆、Prompt 与并发）：[v3 冻结契约](docs/v3-contracts.md)
- AI Agent 项目级规则：[AGENTS.md](AGENTS.md)
- 第三方美术与素材合规台账：[第三方素材来源清单](docs/THIRD_PARTY_ASSETS.md)
- 总体架构与 UML 基线：[计划书 2.1](docs/project-plan-v2.md) · [UML 设计图](docs/uml-v2/README.md) · [汇报材料](deliverables/README.md)

历史阶段说明、旧版 ABC 分工及 W1/W2 验收存证已统一归档至 [docs/archive/](docs/archive/README.md)（仅供追溯与答辩举证，不再作为新功能开发限制）。

## 目录

```text
.
├── backend/
│   ├── app/
│   │   ├── api/                 # HTTP路由、健康检查、DTO
│   │   ├── application/         # SimulationFacade、CommandProcessor等接口
│   │   ├── domain/              # World、WorldCommand、RunState等领域边界
│   │   ├── cognition/           # CognitionObserver、PerceptionService等接口
│   │   ├── ports/               # ModelGateway、仓储契约
│   │   ├── infrastructure/
│   │   │   ├── postgres/       # SQLAlchemy Base与14张表的ORM
│   │   │   ├── redis/          # redis.asyncio连接
│   │   │   ├── providers/      # ProviderAdapter接入位置
│   │   │   └── realtime.py
│   │   ├── workers/            # runtime、outbox、cognition入口
│   │   └── bootstrap.py        # 共享配置、资源装配与关闭
│   ├── alembic/                # 0001基线、0002数据模型、0003 W2增量迁移
│   ├── tests/
│   ├── pyproject.toml
│   └── Dockerfile
├── frontend/                   # 模板编辑、仿真工作台和API客户端
├── docs/                       # 计划书、UML和原型
├── .env.example
└── docker-compose.yml
```

完整后端包和文件名按计划书3.11.8保留。`domain/`不导入FastAPI、SQLAlchemy、Redis或模型SDK；具体连接和资源装配位于`infrastructure/`与`bootstrap.py`。

## 使用Docker Compose启动

需要已运行的Docker Engine或Docker Desktop（Linux容器模式），以及Docker Compose v2.24或更高版本。命令均从仓库根目录执行；首次构建需要连接Python、npm及容器镜像仓库。

首次启动且尚无 `.env` 时，复制环境配置。PowerShell：

```powershell
Copy-Item .env.example .env
```

Bash：

```bash
cp .env.example .env
```

然后校验配置、构建并启动：

```bash
docker compose config --quiet
docker compose up --build -d --wait
docker compose ps
docker compose logs --tail=100 api runtime cognition
```

在浏览器打开 [校园工作台](http://localhost:5173)，按以下顺序演示。

1. 点击「打开校园模板」，填写实验名称，选择「陈宇」。默认出发时间为 5000 仿真毫秒，目的地为活动室。
2. 点击「保存实验」「创建运行」。在运行页点击「校验配置」「启动」。运行起点为教学楼，前往活动室的路线耗时 10 仿真秒。点击地图角色可查看当前目标、决策摘要和观察记忆。
3. 观察「已接收」「已生效」及其对应时间线事件。切换「暂停」「继续」观察位置冻结及恢复。点击「停止」后确认。运行中可通过「发布全体通知」验证观察记忆。
4. 保留原运行，在实验编辑器将陈宇日程改为 8000 毫秒、图书馆，保存后再创建运行。新运行使用新日程，原运行保留旧快照。历史实测样例见[归档状态与事件样本](docs/archive/stage4-w2/evidence/chen-default-run.json)，当前前端角色视图组件在 [AgentSprite](frontend/src/features/workbench/AgentSprite.tsx)。

Runtime 重启会将未结束运行恢复或保持为「已暂停」。在该运行上点击「继续」，等待完成配置校验和生效事件。可用 `docker compose exec -T api python -m app.seed` 添加旧通知演示。此操作创建或复用 `demo-campus-run`，适合验证旧运行读取。

角色的日程按仿真时间触发。若上一段行程尚未结束，新日程到点后会从角色当时的位置改道。例如 3000 毫秒去图书馆、4000 毫秒去宿舍，角色会在去图书馆途中转向宿舍。暂停时日程随仿真时钟一起冻结。

默认访问地址：

| 入口 | 地址 | 功能 |
| --- | --- | --- |
| 前端 | http://localhost:5173 | 模板编辑、规则运行、地图、角色记忆和事件时间线 |
| API文档 | http://localhost:8000/docs | FastAPI OpenAPI文档 |
| API存活 | http://localhost:8000/health/live | API进程响应 |
| API就绪 | http://localhost:8000/health/ready | 实际检测PostgreSQL与Redis，失败返回503 |
| 前端代理 | http://localhost:5173/api/health/ready | 验证浏览器→Nginx→API链路 |

若修改`.env`中的端口，请同步调整上述地址。

## 六个服务与启动顺序

| 服务 | 镜像/入口 | 职责 |
| --- | --- | --- |
| frontend | Vite构建产物＋Nginx | 提供静态页面，代理`/api/`与`/ws/`路径 |
| api | 共享后端镜像，`app.api.main:app` | 先执行`alembic upgrade head`，再启动Uvicorn |
| runtime | 同一后端镜像，`python -m app.workers.runtime` | 处理持久化命令，原子提交事件并发布Outbox |
| cognition | 同一后端镜像，`python -m app.workers.cognition` | 观察记忆、规则任务、日程唤醒与 PostgreSQL 补偿 |
| postgres | PostgreSQL 17 | 同一数据库供三个后端进程共享 |
| redis | Redis 7.4 | Streams运行环境，启用AOF持久化 |

`api`是后端镜像的唯一构建入口，`runtime`和`cognition`复用相同`BACKEND_IMAGE`。PostgreSQL与Redis健康后，API执行迁移并启动；API就绪后再启动Worker和前端。没有额外的迁移服务。依赖检查失败时，Worker应暴露启动失败而非假装运行成功。

API负责真实依赖就绪检查及display组消费；前端`/healthz`只检查静态服务器。`/ws/runs/{run_id}/updates`向浏览器发送增量提示，浏览器再按seq补拉权威事件。Redis暂时不可用时就绪检查返回503，已运行API仍可将通知保存到PostgreSQL，后台循环在故障恢复后继续处理。

Alembic保留空的`0001_baseline`，`0002_core_schema`创建计划书3.9节的14张表，`0003_w2_runtime`增加W2事件约束和实验创建幂等元数据。新环境执行`alembic upgrade head`会依次应用三版；已有数据库从当前版本增量升级。API与Worker不调用`metadata.create_all()`。回退到`0001_baseline`会删除第二阶段全部业务表，仅用于可丢弃的测试库。

## 环境变量

根目录`.env`由Compose读取并显式传入后端；`.env.example`提交到仓库，真实`.env`被忽略。

| 配置 | 用法 |
| --- | --- |
| `BACKEND_IMAGE` | 三个后端服务共用的镜像标签 |
| `APP_ENV` | 当前运行环境 |
| `POSTGRES_HOST/PORT/USER/PASSWORD/DB` | 数据库连接；容器中主机名为`postgres`，端口5432 |
| `DATABASE_URL` | 可选覆盖，使用`postgresql+asyncpg://`；留空时从`POSTGRES_*`构造 |
| `REDIS_URL` | 容器中默认`redis://redis:6379/0` |
| `WORKER_POLL_INTERVAL_SECONDS` | Outbox 和流消费轮询间隔，默认 0.25 秒 |
| `EVENT_STREAM` | 领域事件 Stream，默认`campus:events` |
| `CONSUMER_RETRY_IDLE_MS` | pending消息回收前的最小空闲毫秒数 |
| `CONSUMER_RECONCILE_INTERVAL_SECONDS` | 各消费组独立PG补偿间隔，默认3秒 |
| `BIND_ADDRESS` | 宿主机绑定地址，默认127.0.0.1 |
| `FRONTEND_PORT/API_PORT` | 宿主机HTTP端口 |
| `POSTGRES_PUBLISHED_PORT/REDIS_PUBLISHED_PORT` | 本机开发工具使用的映射端口；不改变容器内部端口 |
| `VITE_PROXY_TARGET` | 本机Vite代理目标，默认本机8000端口 |

浏览器HTTP请求使用相对`/api`路径，WebSocket使用同源`/ws`路径。Vite开发服务器和Nginx去掉对应代理前缀；业务API自身不增加该前缀。后端配置中的模型密钥不得通过`VITE_*`暴露到浏览器，本阶段不需要模型账户。

## 本机开发与检查

本机开发需要Python 3.12、Node.js 22.12或更高版本。容器镜像负责容器内依赖；本机调试使用独立虚拟环境。

先只启动基础依赖：

```bash
docker compose up -d --wait postgres redis
python -m venv .venv
```

PowerShell从仓库根目录安装并设置本机连接：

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

数据库用户名、密码、名称及发布端口如有修改，本机环境变量也应使用同一组值。另开终端可从`backend/`运行`python -m app.workers.runtime`或`python -m app.workers.cognition`，使用同一虚拟环境和本机连接变量。Worker接收Ctrl+C或容器SIGTERM后关闭连接并退出。

前端另开终端：

```bash
cd frontend
npm ci
npm run dev
```

前端默认代理到本机8000端口；也可将`VITE_PROXY_TARGET`设为其他API地址。若同机已运行Compose前端，需先停止它或选择其他Vite端口。

检查命令：

```powershell
# 从仓库根目录运行后端测试
.\.venv\Scripts\python.exe -m pytest backend/tests
```

```bash
cd frontend
npm run typecheck
npm run build
npm test
```

后端的版本以`backend/pyproject.toml`中的固定值为准；前端直接依赖固定版本并提交`package-lock.json`，容器使用`npm ci`安装。

## 更新与停止

工程文件构建进镜像，不默认挂载宿主机源代码。修改后重建：

```bash
docker compose up --build -d --wait
docker compose down
```

`down`保留命名卷；PostgreSQL和Redis数据保存在各自卷中。仅需清空本地开发数据时使用`docker compose down --volumes`。已有PostgreSQL卷不会因修改`.env`自动重建用户或密码。

## 当前切片与下一阶段

`SimulationFacade → CommandInbox → CommandProcessor → World`处理通知、控制和行动。`Scheduler`通过运行锁与 UoW 推进时间和完成动作。规则观察者消费已提交的事件，`DecisionService`按角色日程提出 MOVE 或 WAIT，再进入同一命令链。时间线按 seq 补齐，地图按服务端动作分段和仿真时间插值。迁移 head 为 `0003_w2_runtime`。模型对话、复杂行动和历史回放属于后续周次。

## 第一阶段验证记录

已通过前端TypeScript检查与构建、后端5项配置/健康/退出测试、依赖兼容性检查、Alembic离线迁移、目录与领域依赖边界检查，以及官方Compose JSON Schema校验。健康测试使用测试替身，不替代真实PostgreSQL/Redis联调。

2026-11-05已在用户授权的Ubuntu 26.04服务器上完成镜像构建与六容器实际启动验证：四个带探针服务healthy，两个Worker持续running且无异常重启。真实PostgreSQL/Redis连接、Alembic基线、Nginx代理、静态资源、共享后端镜像ID、容器内5项测试及Worker正常退出/重启检查均通过。

详见[服务器验证记录与访问方式](docs/archive/w1-history/server-verification-2026-11-04.md)及[机器可读验收结果](docs/archive/w1-history/server-verification-2026-11-05.json)。首次构建使用了用户批准的腾讯云Docker镜像源；为解决官方PyPI下载缓慢，后端构建另外使用了项目级临时SSH代理与构建网络覆盖，Dockerfile及依赖版本未改，代理通道已关闭且未写入运行镜像环境。现有镜像可用`docker compose up -d --no-build --pull never --wait`直接启动。

## 第二阶段验证记录

本地101项测试通过，真实PostgreSQL测试默认跳过；在服务器的独立测试库显式启用后，全部116项测试通过。已实际验证空库升级、14张表、ORM结构比对、回退至`0001_baseline`及重新升级；重新升级后的15项数据库集成测试也通过。

第二阶段验收时独立测试库已清理，运行实例仍为第一阶段版本。该历史记录之后，第三阶段已将原运行实例实际升级至`0002_core_schema`，见下文。接口约定与迁移命令见[第二阶段说明](docs/archive/w1-history/stage2-contracts.md)。

## 第三阶段验证记录

已完成前后端镜像构建，并将原六容器环境升级到`0002_core_schema`，保留原PostgreSQL/Redis容器及数据卷。默认运行已初始化；现在可以发布通知、查看时间线和陈宇等角色的观察记忆。

后端本地135项测试通过；最终镜像连接真实PostgreSQL/Redis时175项通过。前端6项逻辑测试、类型检查和构建通过。实际服务器浏览器10项检查，以及Runtime/Cognition重启、重复投递和Redis临时中断恢复检查均通过。验收快照中6条通知产生48条记忆，两组分别处理8次投递，pending和lag均为0。

完整启动、SSH访问、实际结果及未完成事项见[第三阶段说明](docs/archive/w1-history/stage3-walking-skeleton.md)，结构化证据见[第三阶段验收结果](docs/archive/w1-history/stage3-verification-results.json)。模型决策、角色行动、完整运行控制和历史回放不在本阶段交付范围。
