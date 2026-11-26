# 第一周 A 综合验收

2026-11-19，覆盖旧 W2 的 A、B、C 功能。依据六周计划的本周交付和 W2 冻结契约。[六周计划](../six-week-team-plan.md) · [W2 契约](contracts.md) · [U02](../uml-v2/diagrams/U02-components.puml)

初始基线通过 204 项本地检查。A 的配置、运行创建、World、Scheduler、事务与迁移可复用。公开实验入口、认知任务 Worker、扩展读取视图与地图工作台已从当前基线补齐。启动调用经正式 FastAPI 和三个后端进程装配。

规则链路由认知观察者保存任务，`DecisionService` 对角色自己的上下文执行规则策略，事务内提交 `ProposeAction`。Runtime 校验后提交权威状态与事件。复现了一个临界竞态：在 4999 ms 计算的 WAIT 到 5000 ms 才进入 World，会被判作永久的 `invalid_schedule`，后续唤醒丢失。修复后保留到期唤醒点，到期前产生的 WAIT 不会把异地日程标为完成；新增用例与真实数据库回归一并通过。流消费和 Outbox 的默认轮询间隔调为 250 ms，便于及时处理初始刺激。

## 实际环境

- 使用现有 Ubuntu 服务器上的独立 Compose 项目 `campus-w2-final-1119`，前端仅监听服务器环回 43931。两个 Worker 和 API 使用同一镜像。Playwright 控制 Chromium 经 SSH 转发访问实际 Nginx、API 和 Worker。
- 根 Compose 的六个服务实际启动。PyPI 构建使用项目临时代理，镜像由仓库 Dockerfile 构建，启动使用原 Compose 配置。隔离环境的迁移 head 为 `0003_w2_runtime`。原 W1 项目另行运行，原数据库版本为 `0002_core_schema`。
- 本地从仓库根目录通过 `docker compose up --build -d --wait` 启动，再访问前端默认的 5173 端口。在服务器复看可使用 `ssh -NT -L 53931:127.0.0.1:43931 ubuntu@SERVER_HOST`，随后访问 [本机转发端口](http://127.0.0.1:53931)。

[README 启动与演示](../../README.md#使用docker-compose启动) · [部署实测记录](evidence/deployment-evidence.txt) · [B/C 交接](handoff-BC.md)

## 验收结果

| 场景 | 状态 | 实际结果 |
| --- | --- | --- |
| 正式浏览器入口 | 通过 | 模板读取、实验保存、服务端日程 ID 再编辑、DRAFT 创建、校验与启动通过。已提交的创建响应被中断后，以同一请求重试返回同一运行，列表只有一条。真实 422 显示到角色起点字段。[浏览器记录](evidence/browser-results.json) · [字段截图](evidence/browser-field-error.png) |
| 陈宇首个规则任务 | 通过 | `RunStarted` #2 产生 8 条首次任务，全部提交过提案并得到 `DecisionRecorded`。同一运行中陈宇的初次 WAIT 在 230 ms 生效，随后到期唤醒。MOVE 任务通过提案命令连到 #21 `DecisionRecorded` 与 #22 `ActionStarted`，#37 `AgentArrived` 引用同一动作。[八条首任务](evidence/first-job-trace.json) · [任务和提案因果](evidence/final-recovery.json) |
| 默认移动和改日程对照 | 通过 | 默认教学楼→活动室，5234 ms 出发、15256 ms 到达，预计结束 15234 ms，延迟 234 / 22 ms。修改为 8000 ms→图书馆后，8004 ms 出发、16030 ms 到达，预计结束 16004 ms，延迟 4 / 26 ms。均在 0–1000 ms。数据库核对旧运行快照仍为活动室。[浏览器结果](evidence/browser-results.json) · [快照对照](evidence/final-recovery.json) |
| 暂停、继续与停止 | 通过 | 2238 ms 暂停，等待 2.6 墙钟秒，仿真时间与位置保持。移动中暂停和继续事件均在 6738 ms，保留同一动作与连续位置。另一运行途中停止坐标为 (139.0625, 100)，地点和当前动作为空。旧 epoch 提案与完成命令均拒绝，无到达事件。[暂停截图](evidence/browser-paused.png) · [停止截图](evidence/browser-stopped.png) · [恢复及拒绝回执](evidence/final-recovery.json) |
| 断线、连续事件与旧版读取 | 通过 | 离线期间地图冻结且操作禁用。重连先请求 state，再请求 events，从已同步 #24 补到 #37 到达。同一次运行的完整样本 seq 1–37 连续。旧版运行保留操场及静态角色位置，浏览器可读取。[状态与事件](evidence/chen-default-run.json) · [到达截图](evidence/browser-arrived.png) · [旧版与附加回执](evidence/browser-receipts.json) |
| 命令反馈 | 通过 | 浏览器看见通知先「已接收」后「已生效」，原因与本命令 ID 匹配。第二客户端先暂停时，本次暂停显示「已是目标状态」；第二客户端抢先停止时，本次继续显示「已拒绝」。两个回执均没有虚构事件。[附加浏览器实测](evidence/browser-receipts.json) |
| 十次重试与两组去重 | 通过 | 同一通知请求重试 10 次，保留同一条命令。通知和到达各重复投递 10 次，展示与认知分别读取 20 条。原通知 8 条记忆，原动作 1 条到达，原到达来源 1 条规则任务。两个组 pending 和 lag 归零。[组计数及数据库核对](evidence/final-recovery.json) |
| 租约、Worker 重启与 Redis 中断 | 通过 | 持久化领取后放弃处理，实际 15 秒租约到期后由正常 Cognition Worker 接管，attempts=2，仅一条提案。停止隔离 Redis 后，权威通知成功提交，Outbox 保留待投递记录；重启 Redis 后发布成功、两个组清空积压、对应 8 条记忆。[恢复结果](evidence/final-recovery.json) |
| Runtime 重启 | 通过 | DRAFT、READY、RUNNING 转 PAUSED 并记录原状态，原 PAUSED 保持且无重复暂停事件。终态运行保持。继续未曾启动的运行生成 RunStarted，已经启动的生成 RunResumed。隔离业务库模型调用数为 0。[恢复结果](evidence/final-recovery.json) |
| 正式构建与回归 | 通过 | 前端类型检查、构建与 10 项测试通过。后端正式镜像连接真实 PostgreSQL/Redis，285 项通过、0 跳过。增量迁移 0002→0003 前后的旧运行和旧事件行摘要一致，`alembic check` 一致。[后端测试](evidence/backend-tests.txt) · [增量迁移](evidence/incremental-migration.txt) · [部署状态](evidence/deployment-evidence.txt) |
| 两名非开发同学真人走查 | 未执行 | 本轮只有自动化 Chromium 和远程隔离环境，没有两名实际参与者。组员可按交接文档复跑。 |

首次故障脚本要求通知自己的 Outbox 行先出现重试，结果在 25 秒时超时。数据库显示前序到达事件已经重试，后面的通知按同一运行的发布顺序排队。修正观测条件并保留首次结果，复跑通过。前端构建有产物体积提示，后端有 Starlette/AnyIO 既有弃用提示。[首次故障检查](evidence/recovery-first-attempt.json) · [复跑](evidence/final-recovery.json)

## 复现

1. 在空数据的 Compose 项目执行 `docker compose config --quiet` 和 `docker compose up --build -d --wait`。用 `docker compose ps` 检查六个服务，通过代理访问 `/api/health/ready`。检查迁移时使用 `docker compose exec -T api alembic current` 和 `docker compose exec -T api alembic check`。
2. 按 [B/C 交接](handoff-BC.md) 进行两次浏览器运行。分别在接近第 2 秒及移动中点击暂停，再继续。用开发者工具离线模拟观察位置冻结和请求顺序。在浏览器查看通知反馈，并比较各角色详情的 `source_event_id`。
3. 同一 `request_id` 和原请求体重发 10 次。将可信事件样本分别重复加入隔离 Redis 的 Stream，等待 `redis-cli XINFO GROUPS campus:events` 的两个组耗尽。数据库比较 `commands`、`decision_jobs`、`events`、`consumer_receipts` 和 `memories`。
4. 只在隔离项目测试进程中断。让一条已领取任务等到真实租约过期，检查 Worker 复领及提案数；短停 Redis 时发通知，观察 Outbox 待发送项后启动 Redis。准备四种未结束状态和一个终态再重启 Runtime，查询状态和恢复事件。真实租约、并发幂等及原子性也可运行下列测试。

```bash
# 从隔离 Compose 项目执行。测试使用另一个数据库及 Redis 15 号数据库。
docker compose exec -T postgres sh -c 'createdb -U "$POSTGRES_USER" campus_week1_regression_test'
docker compose exec -T -e POSTGRES_DB=campus_week1_regression_test api alembic upgrade head
docker compose exec -T -e POSTGRES_DB=campus_week1_regression_test -e RUN_POSTGRES_TESTS=1 -e RUN_REDIS_TESTS=1 -e REDIS_URL=redis://redis:6379/15 api python -m pytest -q -p no:cacheprovider
```

```bash
cd frontend
npm ci
npm run typecheck
npm test
npm run build
```

浏览器检查包含最终镜像上的 13 项主流程与 3 项附加检查，故障和因果脚本另有 7 项通过。原 W1 真实模型连通性预研依旧待做。原创美术、成品动画、社会规则与模型对话按六周计划进入后续交付。

最初使用相同依赖的预验收环境先跑了模板、保存和 DRAFT 创建，最终版本随后用正式镜像重跑。[预验收浏览器记录](evidence/browser-early.json) · [预验收截图](evidence/early-template.png)
