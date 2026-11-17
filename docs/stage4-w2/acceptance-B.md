# B 施工验收记录：规则任务、可靠投递与系统组装（W2）

- 依据：[B施工计划](B-cognition.md) 与 [统一施工契约](contracts.md) 第 5—7 节。
- 基线：`508ca82 docs: add W2 construction plans and fixed team contracts`（W1 通知纵向切片）。
- 验收时间与环境：2026-11-17；Python 3.13.5 venv（`repo/.venv`，依赖全部按 `backend/pyproject.toml` 固定版本安装，无构建失败）；PostgreSQL 17.5 便携发行版（EDB x64 binaries zip），`127.0.0.1:5432`，数据库 `campus_test`，`alembic upgrade head` → `0002_core_schema`（二次执行无变化，幂等）。
- 范围边界：本文只记录 B 责任线的实际结果。A 的 World/生命周期/RuleContextReader/事务内命令写入器与 C 的 HTTP 路由不在本次交付内；依赖它们的“第 4 日真实服务组装”与六服务端到端验收按缺口如实记录，不以替身测试冒充。

## 1. 交付代码清单

| B 计划条目 | 实现文件 | 说明 |
| --- | --- | --- |
| 1 规则观察者 `rule-decisions-v1` | `app/cognition/observers.py`、`app/infrastructure/postgres/rule_jobs.py` | 白名单 RunStarted/RunResumed/AgentArrived/ActionRejected/RunStopped；收据与任务创建/合并/取消同事务；schema=1、终态、来源 epoch 失效只记收据；RunStopped 例外取消未完成任务；原 cognition 通知记忆观察者与收据未改 |
| 2 DecisionService→RuleDecisionStrategy 及上下文扩充 | `app/domain/decisions.py`、`app/domain/strategies.py`、`app/application/decision_service.py` | 规则只取本角色未完成日程，MOVE/WAIT，source=rule；不读通知自由文本、不计算路线或坐标；model_allowed=false 直走规则，模型失败降级保留 |
| 3 持久化任务领取/租约/重试/人工重试 | `app/application/decision_jobs.py`、`app/ports/jobs.py`、`app/infrastructure/postgres/rule_jobs.py`、`app/retry_job.py` | 15 秒租约、claim token + attempt、最多 3 次领取、1/2 秒两次退避、第 3 次进入 failed；`python -m app.retry_job --job-id` 按契约五条件重置，拒绝已完成/过期/已有提案任务 |
| 4 结果+completed+ProposeAction 同事务 | `app/application/decision_jobs.py` | `request_id=proposal:{job_id}`；Run共享锁→Job锁→命令写入顺序；旧 claim 提交整体回滚 |
| 5 仿真时间唤醒 | `app/application/wake.py`、`app/infrastructure/postgres/rule_jobs.py`、`app/config.py` | 每 250ms 读 RUNNING schema=2 的 AgentState.plan 到期点；固定 wake 任务键；来源必须是真实 DecisionRecorded；无日程不空转；暂停不领取不推进；继续后重新读取权威时间 |
| 6 Outbox/双消费组/ACK后置/pending回收/PG补偿 | `app/infrastructure/redis/transport.py`、`app/workers/consumers.py` | 按 seq 顺序应用、失败停批保持 pending、未订阅事件不静默 ACK、默认收据观察者兜底；display 组订阅全部事件类型；补偿按 consumer_name 与事件范围独立执行 |
| 7 DecisionReadService 与装配 | `app/application/decision_read.py`、`app/infrastructure/postgres/decision_read.py`、`app/bootstrap.py`、`app/workers/*`、`docker-compose.yml`、`.env.example` | agent_status/run_status；`build_cognition_loops`/`build_rule_services`/`build_decision_reads`；决策任务循环在 A 的 RuleContextReader/命令写入器未装配时降级记录并空转，不影响 W1 通知链路 |

B 计划要求“不修改 A/C 拥有文件”：`git status` 显示改动仅限 B 拥有的模块（`domain/decisions.py`、`domain/strategies.py`、`cognition/`、`application/decision_service.py`、Redis 传输、Outbox 相关、Worker、`bootstrap.py`、`workers/base.py`、Compose/.env）与新增 B 文件；A 的 `domain/commands.py`、`domain/events.py`、`domain/world.py`、`domain/campus_world.py`、`domain/run_states.py`、`ports/repositories.py`、`application/command_processor.py`、`application/simulation_facade.py`、`workers/runtime.py`、`infrastructure/postgres/repositories.py|models.py|observations.py|workbench.py|demo.py`、`alembic/`、`api/` 均未改动。

## 2. 测试与回归证据（真实执行结果）

### 2.1 纯单元/替身测试（无外部服务）

`python -m pytest -q`：**186 passed, 26 skipped**（skip 为 PG/Redis 门控用例）。

| 文件 | 覆盖 | 结果 |
| --- | --- | --- |
| `tests/test_rule_strategy.py`（12） | 四种规则分支、日程排序、next_evaluation、任务键/request_id 派生、W1 旧调用兼容 | 全过 |
| `tests/test_rule_observer.py`（20） | 白名单、拒绝码处置表、第 3 次连续拒绝停止、非白名单忽略 | 全过 |
| `tests/test_decision_jobs.py`（6） | 领取→评估→同事务提交、WAIT 同链、1/2 秒退避与第 3 次失败、旧 claim 丢弃、模型禁用/失败降级 | 全过 |
| `tests/test_wake.py`（3） | 固定唤醒键、空目标不空转、拒绝不重复 | 全过 |
| `tests/test_rule_messaging.py`（6） | seq 顺序应用、失败停批不 ACK、未订阅不 ACK、默认观察者、notify 返回 | 全过 |
| `tests/test_retry_job.py`（3） | CLI 入口与参数、RetryOutcome 契约 | 全过 |
| 原有纯测试 | contracts 70、notice_domain 20、health、config、models 26、workbench_api 9、workers 2 等 | 全过（无回归） |

### 2.2 真实 PostgreSQL 测试（RUN_POSTGRES_TESTS=1，campus_test）

`tests/test_rule_persistence.py`：**16 passed**。覆盖：RunStarted 建 8 角色根任务与重投去重、刺激合并不覆盖上下文、RunStopped 取消未完成任务、schema=1/终态/来源 epoch 失效只记收据、拒绝码派生链与第 3 次连续拒绝停止、租约失效重领与旧 claim 回滚、结果与命令同事务回滚、pending 提案阻断同角色领取、暂停不领取/继续可领取、唤醒查询与幂等及暂停/动作/epoch 防护、只读摘要（pending/已应用 idle/被拒 failed）、人工重试五条件、补偿范围与幂等。

### 2.3 上一阶段 PG 回归补跑（本阶段之前未实际执行的回归）

真实 PG 上执行：`test_postgres_integration.py`（15）、`test_notice_persistence.py`（16）、`test_notice_messaging.py` PG 部分、`test_demo_seed.py`（3）、`test_workbench_consistency.py`（1）：**全部通过**，与 B 新增套件合计 **242 passed, 1 skipped**。

### 2.4 真实 Redis 测试

`tests/test_notice_messaging.py::test_real_redis_independent_groups_pending_reclaim_and_restart` 仍为 skip。原因：本机 Docker 引擎无法启动（`com.docker.service` 启动需管理员，会话无提权路径；Docker Desktop 两次拉起后引擎未出现），本机亦无本地 Redis 安装；便携 PostgreSQL 可直接运行，但 Redis 6.2+（需 XAUTOCLAIM）无官方 Windows 二进制。此项如实标注未执行，不作通过处理。

### 2.5 汇总

- 无 PG：`186 passed, 26 skipped`（1.36s）
- 有 PG：`242 passed, 1 skipped`（11.09s）
- 命令（backend 目录）：
  `$env:RUN_POSTGRES_TESTS="1"; $env:POSTGRES_HOST=127.0.0.1; $env:POSTGRES_PORT=5432; $env:POSTGRES_USER=campus; $env:POSTGRES_PASSWORD=campus_dev_password; $env:POSTGRES_DB=campus_test; python -m pytest -q`

### 2.6 装配与命令烟测（真实 PG）

- `build_cognition_loops(resources)` 返回 `(run_cognition, decision_job_loop, wake_loop)`；`build_decision_reads` 返回 `DecisionReadService`；装配无导入错误。
- `python -m app.retry_job --job-id job-missing`（真实 PG）：输出 UTF-8 JSON `{"job_id": "job-missing", "allowed": false, "reason": "任务不存在"}`，退出码 1（拒绝路径）；stdout 已强制 UTF-8，管道内字节验证为合法 UTF-8。

## 3. 已知限制与缺口（如实登记）

1. **A 未交付的服务**：仓库中不存在 `RuleContextReader.load`、`PostgresTransactionalCommandWriter(session).append`、`CommandProcessor.advance_time` 与 Experiment/Run 服务。因此 `build_cognition_loops` 的决策任务循环在缺少 A 适配器时降级（日志“decision job loop degraded: A 的 RuleContextReader/... 尚未装配”），W1 通知链路不受影响；**六服务端到端“陈宇第 5 秒移动、暂停冻结、重启恢复”验收未执行**，属于 A/C 交付后才能完成的联调项，不由本交付冒充。A 交付后接线点已固定：`build_cognition_loops(resources, context_reader=..., writer_factory=...)`。
2. **C 未交付的 HTTP 路由**：`DecisionReadService.agent_status/run_status` 已就绪，路由与页面由 C 接。
3. **Redis 中断恢复的真实服务证据**：因无 Redis 6.2+ 环境未实测；Outbox 积压、pending 回收与重启防护由替身/消息测试与 PG 租约测试覆盖（2.1/2.2），真实 Redis 项如实标注跳过。
4. **W1 模型连通性预研缺项**：原 W1“真实模型最小调用”仍是单独待补项，与本轮零模型规则验收无关，不混入本轮业务验收。
5. `artifact-manifest.json` 为上一阶段交付清单，本次未重新生成（B 计划未要求）。

## 4. 结论

B 责任线第 1—3 日交付（规则观察者、任务租约与重试、规则策略、唤醒、可靠投递、只读摘要、维护命令、测试替身与 PG 回归）已完成并在真实 PostgreSQL 上验证；第 4 日装配代码已按契约入口写好，A 的服务与 C 的路由到位后即可接入；第 5 日证据中不能执行的项（真实 Redis、六服务、端到端规则演示）已按条款如实登记，未以替身或文档冒充通过。
