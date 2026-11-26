# W2 A交付与验收记录

记录日期：2026-11-17。依据为本目录施工总计划、A-runtime及contracts，未修改施工契约、主计划、0001/0002迁移或B/C负责文件。

## 可行性结论

计划可实施。现有14张表足以保存动作、权威计划与快照；只需0003增加ConfigValidated事件CHECK及实验创建意图摘要。DRAFT/READY恢复为PAUSED是契约明确的恢复例外，与主计划3.6一致。必须扩展World、State、仓储与UoW，不能只添加定时循环。

## 已交付代码

| 能力 | 入口与行为 |
| --- | --- |
| 配置与实验 | `domain/configuration.py`固定模板、强类型字段及带loc的ConfigurationError；`application/experiments.py`的ExperimentService；`infrastructure/postgres/experiments.py`原子保存、全局角色ID、创建意图幂等。外层name覆盖config.name；旧实验只读；编辑不改初始意图摘要 |
| 运行创建 | `application/runs.py`的RunCreationService；`infrastructure/postgres/runs.py`锁定实验并复制快照，同事务创建DRAFT、5地点、8角色、1活动。重复run_id复用原运行，不重新复制配置 |
| 世界执行 | `domain/campus_world.py`的CampusWorld、`run_states.py`的六种State；ValidateConfig、StartRun、PauseRun、ResumeRun、StopRun、MOVE/WAIT及CompleteAction。无变化控制保留固定reason且不产生事件 |
| 路线与位置 | `domain/movement.py`按边耗时和route_id序列确定性最短路；分段计时、段内按折线长度插值。开始时间取实际仿真时间；停止保存插值坐标，中途停止location_id=null |
| 原子执行与恢复 | `application/command_processor.py`统一处理命令、advance_time和recover_run；运行锁覆盖世界加载、seq、事件、Outbox及结果。恢复DRAFT/READY/RUNNING/PAUSED，原PAUSED不重复发事件；继续前校验快照，按历史RunStarted决定首次启动或继续 |
| 调度 | `application/scheduler.py`及`workers/runtime.py`每250ms、1×推进；失败不移动时钟锚点；真实迁移重建锚点，无变化控制保留锚点。到期完成输入使用固定SHA-256请求键和真实ActionStarted因果链 |
| 核心仓储 | `infrastructure/postgres/repositories.py`的RuntimeCommandCodec、PostgresTransactionalCommandWriter、World仓储及完整回执查询。控制越过暂存提案；PAUSED新通知也能及时拒绝。JSONB以深复制隔离，避免嵌套计划变更漏存 |
| 规则上下文 | `ports/repositories.py`的RuleContextReader；`infrastructure/postgres/rule_context.py`共享运行锁一致读取。返回W2RuleContext（现有DecisionContext子类），含自身日程/状态/可见记忆及公开地图，model_allowed=false；未改B拥有的decisions.py |
| 迁移 | `backend/alembic/versions/0003_w2_runtime.py`新增nullable creation_intent_hash:String(64)，扩展ck_events_type。旧记录保持null；回退时若已有ConfigValidated事实，旧CHECK会拒绝回退，迁移事务不会删除事实 |

WAIT经过World增加plan_version并记录DecisionRecorded，不创建计时动作。未来日程WAIT携带对应schedule_id，仅到时且已经在目标地点才完成日程。未来唤醒由B读取World保存的计划实现。

## B/C接线入口

A工厂集中位于`app.infrastructure.postgres.factories`，接受现有Resources：

```python
from app.infrastructure.postgres.factories import (
    build_processor, build_facade, build_experiment_service,
    build_run_creation_service, build_rule_context_reader,
)
```

- Runtime已直接使用A的build_processor及Scheduler；启动先统一恢复，再处理输入及推进时间。B仍拥有bootstrap、API lifespan及认知装配。
- C的实验路由调用ExperimentService；`default_template()`为同步纯数据调用，其余入口为async。create返回created与experiment，HTTP响应只取experiment。RunCreationService返回created与run；CreationRunSummary包含契约规定的experiment_id，C映射到自己拥有的RunSummary。
- C将ConfigurationError.detail原样映射为422；ExperimentNotFound、RuleActorNotFound按资源映射404；RequestConflict映射409。HTTP协议、页面及DTO扩充仍由C完成。
- B在任务事务持运行共享锁后使用`PostgresTransactionalCommandWriter(session).append(envelope, correlation_id, causation_id)`，不另开提交事务。提案request_id保持`proposal:{job_id}`。
- RuleContextReader.load自开一致读取事务；B先提交任务领取事务，再调用它取得上下文，计算期间不持数据库锁，避免跨会话锁等待。
- 根命令默认correlation_id=request_id，SimulationFacade支持显式correlation_id；派生输入继承根追踪，世界直接结果的causation_id均为command_id。
- C现有Workbench回执仍是W1单事件读取：须接入`await receipt_from_record(session, record)`。此A共享入口用一条SQL同时读取最新状态与全部直接因果事件，按seq排序；commands.result_event_id仅保留首个指针。不要把旧读取函数当作多结果实现。
- 读取位置使用AgentState.position，动作由action_id/type/payload及started/ends列映射，公开action不含内部schedule_id；如需即时采样可复用movement.action_position。B不得写这些世界字段。
- W2RuleContext是A的兼容交付类型；B扩充其DecisionContext时保留同名字段含义，可直接用`context.model_dump()`转换，无须修改A的世界或读取事务。

## 启动与检查

先恢复PostgreSQL/Redis可用环境，再从backend目录执行：

```bash
python -m alembic upgrade head
python -m app.workers.runtime
```

六服务结构及共享后端镜像入口沿用根Compose，迁移仍由api启动时运行。正式新运行通过应用服务创建；不改写旧seed和旧快照。B/C接线后再执行总计划的完整浏览器及六服务剧本。

本地回归（仓库根目录PowerShell）：

```powershell
Set-Location backend
..\.venv\Scripts\python.exe -m pytest -q -rs
..\.venv\Scripts\python.exe -m alembic upgrade 0002_core_schema:head --sql
```

真实PG测试必须连接**独立、已迁移且数据库名称含test**的测试库，不能指向演示库：

```powershell
$env:DATABASE_URL = 'postgresql+asyncpg://USER:PASSWORD@HOST:PORT/campus_w2_test'
..\.venv\Scripts\python.exe -m alembic upgrade head
$env:RUN_POSTGRES_TESTS = '1'
..\.venv\Scripts\python.exe -m pytest -q tests/test_w2_creation.py tests/test_w2_persistence.py tests/test_w2_scheduler_postgres.py
```

## 实际结果与未完成事项

| 检查 | 实际结果 |
| --- | --- |
| 全量本地后端回归 | **204 passed，13 skipped**；1条既有Starlette/AnyIO弃用警告。13是模块/用例的跳过统计；对应真实集成检查已在下述服务器独立环境显式启用并通过 |
| 新增A本地用例 | 配置21、World23、Scheduler15、上下文3、CommandProcessor5，共67项通过；包含暂停冻结、移动时间/插值、停止失效、恢复、事务替身回滚、日程ID稳定性及无变化控制锚点 |
| 0002→0003离线SQL | 生成成功，新增字段及事件CHECK正确；这不是数据库实际升级 |
| 新增真实PG用例 | 19条随全量测试实际通过；覆盖创建10次并发幂等、世界原子性、嵌套计划保存、完整回执、暂存控制/通知优先、四状态恢复、日程ID稳定保存、上下文共享锁及完成输入10次并发去重 |
| 真实PG与Redis全量回归 | **264 passed，0 skipped**，耗时24.78秒；显式开启RUN_POSTGRES_TESTS与RUN_REDIS_TESTS。使用服务器原共享后端镜像的固定依赖，挂载本轮源码只读，临时测试容器已自动删除；不是新运行镜像构建验收 |
| 数据库实际迁移及ORM比对 | 独立库campus_w2_a_test_20261117_1904从空库升级至0003；alembic check返回No new upgrade operations detected。验收后删除本次临时测试库，保留日志 |
| 原六服务状态 | 只读复查通过，四个探针服务healthy、两个Worker运行；原运行库保持0002且1个原运行，未升级部署或重启已有容器 |
| 浏览器完整W2流程及1000ms调度容差 | **未执行**；需B的规则任务、C的HTTP/页面接入及可用环境。单测证明取实际时间，不能替代实际延迟测量 |

首次连接受本机代理路径影响，恢复服务器连接后完成独立测试。首次临时测试容器直接调用pytest时误导入镜像安装的旧app，产生收集错误；改用PYTHONPATH=/app与python -m pytest后，以上264项实际通过，无业务代码变更来规避失败。原始输出见[测试日志](acceptance-A-test-output.txt)。

服务器实际验证的测试入口（已使用独立库环境和只读源码挂载）：

```bash
alembic upgrade head
alembic check
RUN_POSTGRES_TESTS=1 RUN_REDIS_TESTS=1 PYTHONPATH=/app python -m pytest -q -p no:cacheprovider
```

代码、增量迁移及A领域/真实PG验收已交付；完整规则唤醒、六服务新版本部署、真实浏览器及1000ms延迟测量由B/C后续按施工计划完成。LLM、回放、TALK、JOIN_ACTIVITY、完整计时WAIT及地点关闭未实现。
