# 后端决策诊断

在有项目后端运维权限的主机上执行，替换完整 Run ID。无需模型密钥，不调用模型。以下命令适用于部署了本次代码的 Compose 环境。

## 常驻报告

```sh
docker compose exec -T cognition python -m app.diagnostics report RUN_ID
```

同一份 PostgreSQL 只读快照返回三组记录。历史运行也可查询，旧记录缺失的诊断字段返回 null，不根据当前角色状态反推。

| 报告字段 | 统计单位 | 排查方法 |
|---|---|---|
| failed_jobs | 状态为 failed 的任务 | 看任务错误码与尝试次数，取消、等待、重试中均不计入 |
| invalid_outputs | 错误码为 invalid_model_output 或其子类的调用 | 按 call_id 定位，查看 prompt_version、phase、detail、字段类型、目标类别、上下文序号。HTTP 成功仍可能解析失败 |
| rejections | 被世界拒绝的 ProposeAction | 按 job_id 与调用关联，查看来源、动作、原因、事件序号与 timing。直接提交的命令可能没有关联任务 |

例如一项任务中，规划和主决策各解析失败一次，规则兜底也被拒，计为 2 次模型错误、1 次拒绝、0 次任务失败。不得相加作为失败任务总数。

时间差使用仿真毫秒。`elapsed_ms` 从读取上下文到拒绝，包含模型及排队耗时。`remaining_at_observation_ms` 和 `remaining_at_rejection_ms` 都相对原动作截止计算。前者为正、后者非正说明期间跨过截止。若 `action_changed=false`，原动作仍登记在角色上。若为 true，结合动作 ID、计划版本和事件序号区分完成、被中断或替换。跨过截止本身不能证明拒绝原因。

## 临时错误样本

先创建 Run，开启后再进行实验。在 30 分钟内读取，提前结束时可主动清除。

```sh
docker compose exec -T cognition python -m app.diagnostics enable RUN_ID
docker compose exec -T cognition python -m app.diagnostics samples RUN_ID
docker compose exec -T cognition python -m app.diagnostics clear RUN_ID
```

- 默认关闭。开启后按 Run 保留最近 20 条可解析的错误样本，每条上限 4096 字符。用 call_id 关联常驻报告。重复开启不续期，过期或清除后不会由迟到结果重新开启。清除只影响该 Run 的样本，常驻报告不变。
- 仅保留允许字段，包括动作枚举、已知目标的名称或 ID、布尔值和有界时长。未知目标、对话、行动描述等自由文本只保留类型、长度或空白标识。忽略未知字段名及正文。无法提取 JSON 对象时只记录结构化错误，可用时提供解析异常的行列。样本不能还原完整模型原文。
- 样本位于独立 Redis 键，不进入事件流、回放、浏览器接口或普通日志。项目 Redis 启用了 AOF，过期表示在线键不可读，不能保证持久化文件或既有备份同步物理擦除，因此只允许脱敏数据进入 Redis。删除运行前可先清除样本。Redis 异常时允许缺样，仍按原决策规则兜底。
