# W2 C线接线与交付

本分支基于仓库W1代码，按 `C-product.md` 和 `contracts.md` 实现C的前端、HTTP和只读投影。A/B业务尚未合入，不能将本分支当作真实W2运行环境已验收。

## C提供的接入点

`app.api.configuration.router` 已被C拥有的 `app.api.workbench.router` 包含，现有main会自动挂载，无须重复include。B在现有API lifespan中提供：

```python
# A提供对应实例；这些代码由B在装配文件中接入。
app.state.experiment_service = experiment_service
app.state.run_creation_service = run_creation_service
```

实例分别满足 `app.application.configuration.ExperimentService` 和 `RunCreationService` 协议，方法均为async。配置通过FrozenJsonObject传入，服务可使用 `.to_dict()` 获取可变副本；HTTP层不更新ORM、不创建配置快照、不生成规范化角色ID。

| 方法 | 服务结果 | HTTP行为 |
| --- | --- | --- |
| default_template/list/get/replace | 契约中的模板/实验/摘要 | 返回对应DTO；list由A限制最近100条 |
| ExperimentService.create | `{created, experiment}` | created决定201/200，只返回experiment |
| RunCreationService.create | `{created, run}` | created决定201/200，只返回run |

服务抛 `RequestConflict` 对应409，`ResourceNotFound` 对应404，SQLAlchemy故障沿用已有503处理。A的配置字段错误可适配为 `ConfigurationInvalid([{"loc":["config","agents",0,...],"msg":"原因","type":"value_error"}])`，路径相对于请求body；HTTP层添加body前缀并返回422。未装配实例返回明确503，不用临时ORM写操作冒充业务实现。

## 一致读取与B任务摘要

`app.infrastructure.postgres.workbench.build_workbench_queries(resources, decisions=None)` 导出读取工厂。B可在自己拥有的 `bootstrap.build_queries` 中调用：

```python
return build_workbench_queries(resources, decisions=decision_read_service)
```

第二个参数满足 `DecisionReads`：`run_status(run_id)`和`agent_status(run_id,agent_id)`分别返回RuleStatus和DecisionStatus，或相同字段的dict。未接入时schema=2状态明确显示degraded；schema=1保留原读取。

世界读取仍持有Run共享锁直到seq、仿真时间、地点与角色动作全部加载完成；AgentDetail也使用同样的锁。随后释放世界锁再补充任务摘要，不以任务建议替代已执行动作。动作从AgentState的独立列和action_payload读取，位置只在返回DTO中按权威仿真时间计算，不写数据库。

读取依赖A的存储约定：

- `Run.config_snapshot`含schema_version=2及契约配置；`Run.recovery_reason/run_epoch`沿用现有列。
- MOVE的 `action_payload` 保存 `from_location_id,to_location_id,segments`，每段仅含 `route_id,path,duration_ms`；起止时间使用独立列。
- AgentState.plan含 `completed_schedule_ids,last_decision`；current_goal由快照的未完成日程排序取得。
- 旧schema=1返回空routes及空action，位置与操场等地点来自其原快照及已有状态。

回执查询按run_id和causation_id查询全部直接事件、按seq排序，已修复只返回首个result_event_id的问题。A的提交回执也须按同一约定返回全部结果，C不修改A的CommandInbox写入代码。

## 追踪与剩余A/B事项

命令路由接受可选 `X-Correlation-ID` 并转交具备该参数的 `SimulationFacade.submit`。W1 Facade尚无该参数时，显式带Header返回503；不带Header保持W1兼容。A合入 `submit(envelope, *, correlation_id=None)` 后自动接通，无须再改C路由。

真实控制需要A实现ConfigValidated事件枚举/迁移、控制命令解码、World状态迁移、运行快照、时钟与移动。当前W1解码器只完成PublishNotice，不能因HTTP接受控制命令就宣称已执行。B负责规则Worker、任务/故障摘要、恢复装配及六服务部署。

## 给前端同学的答辩要点

前端采用“提交意图、读取事实”：POST返回accepted只说明持久化成功；只有causation_id精确匹配本命令的目标事件才显示生效。固定No-op没有事件，因此通过applied、空result_event_ids和匹配的reason立即完成。

三种时间分开：服务器仿真时间决定行动，服务器时间戳用于追踪，浏览器performance.now仅用于两次快照之间的显示插值。暂停后不把墙钟等待加入仿真时间，断线后不继续推测世界。

客户端每次创建只生成一个ID，未确认响应时保留原内容重试；每个运行的查询键、事件seq和命令持久化键独立。服务端仍负责最终幂等和事务保证。
