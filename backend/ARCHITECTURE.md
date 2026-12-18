# 模块化单体架构

本仓库后端采用**模块化单体（modular monolith）**：单一部署、单一数据库（方案 A 共享 schema），
代码按业务能力切成 7 个纵向模块 + 1 个共享内核，依赖方向由 `tests/test_architecture.py`
与 import-linter 强制执行。

## 1. 目录结构

```
backend/app/
├── kernel/        # 共享内核（叶子）：contract_types（契约基类型）+ models（共享 ORM schema）
├── simulation/    # 仿真运行时（核心，世界状态唯一写者，拥有决策契约）
├── cognition/     # 认知决策（感知→记忆→决策任务→动作提案）
├── experiments/   # 实验配置创作
├── realtime/      # 读模型 + WebSocket 实时展示（CQRS 读侧）
├── replay/        # 快照与只读回放
├── maps/          # 静态地图空间与寻路
├── platform/      # 事件总线 / outbox / 进程壳 / seed（共享基础设施）
├── api/           # 薄壳：仅 router 聚合 + 依赖注入编排（main/health/maps）
├── workers/       # 薄壳：仅进程入口（runtime/cognition）
├── bootstrap.py   # 组合根：把具体适配器装配到应用服务后面
├── config.py      # 进程设置（叶子）
├── seed.py / retry_job.py   # 顶层 CLI
└── assets/        # 静态地图资产（maps 模块的运行时数据）
```

## 2. 依赖规则

> 箭头表示"可以 import"。未列出的方向一律禁止，由架构测试强制。

```
kernel   ─────────────────► (仅自身)
maps     ─────────────────► kernel
simulation / experiments / cognition / realtime / replay / platform
         ─────────────────► 彼此 + kernel + maps（DAG，不反向依赖外层壳）
api / workers / bootstrap / seed / retry_job
         ─────────────────► 上述任意（外层壳 / 组合根，可认识全世界）
```

硬性红线（`tests/test_architecture.py` 强制）：

1. **叶子纯度**：`kernel` 只能依赖自身；`maps` 只能依赖 `kernel`。
2. **外层壳方向**：业务模块（simulation/experiments/cognition/realtime/replay/platform）
   不得 import `app.api` / `app.workers`。

模块间通信：
- 写操作走**领域事件 + Outbox**（`platform/transport.py`、`platform/outbox.py`），不直接调用对方服务；
- 读操作走**读模型投影**（`realtime/queries.py`），不伸手进写模型内部。

## 3. 共享内核与数据库

`kernel/` 是唯一被所有模块依赖的共享内核，且不反向依赖任何业务模块：

- `contract_types.py`：`ContractModel` / `Identifier` / `FrozenJsonObject` / 非负整数 / UTC 时间戳等校验基类型；
- `models.py`：方案 A 单库共享 schema（SQLAlchemy `Base` 与全部表），`alembic/env.py` 从此处加载 `Base.metadata`。

注意：`CommandEnvelope` / `DomainEvent` 等信封被领域枚举（`CommandKind`/`EventType`/`ActionProposal`）
参数化，属于 `simulation` 而非 kernel——避免 kernel 反向依赖领域。

## 4. 决策契约的归属

`DecisionContext` / `ActionProposal` / `RuleScheduleItem` / `ScheduleUpdate` 是 simulation ↔ cognition
的**接缝契约**，归 **simulation** 拥有（`simulation/decisions.py`、`simulation/rule_context.py`）。
cognition 作为纯决策器消费它们：`DecisionContext → ActionProposal`，从不反向让 simulation 依赖 cognition。

## 5. 组合根约定

所有"把具体适配器装配进应用服务"的代码集中在 `bootstrap.py`。各模块内部的
`*_store.py` / `repositories.py` 是**适配器**（实现端口，可 import sqlalchemy/httpx）；
`world.py` / `campus_world.py` / `commands.py` / `events.py` 等是**纯领域**（不 import 框架）。
纯领域文件不得 import `app.platform` 或第三方框架（见 §2 与测试中的纯度审计）。

## 6. 强制执行方式

1. **架构单元测试**（零额外依赖，随现有 pytest 跑）：`tests/test_architecture.py`。
   - 解析 `app/` 下所有 `.py` 的 import（`ast`），校验：
     ① 叶子纯度（kernel/maps）；② 业务模块不反向依赖 api/workers；
     ③ 领域纯度（非适配器文件不 import 同模块适配器）；
     ④ 门面规则（业务模块不跨模块 import 适配器，用棘轮冻结现状）。
2. **import-linter**（可选工具）：`pip install import-linter && lint-imports`。
   - 配置见 `pyproject.toml` 的 `[tool.import-linter]`，覆盖①②。

新增或修改 import 时，先问：它是否跨模块？是否只能走公开门面？是否让叶子模块或外层壳方向被破坏？
