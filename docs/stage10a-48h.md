# 清华园 48 小时认知对照实验

正式运行由操作者启动。每组从 2026-09-07 06:00 到 09-09 06:00，60 倍速下各约 48 分钟。**运行不会自动停止**。请按校园时钟结束，两组依次运行。保留两个 Run 和各自的 ID，后续可直接从数据库取证。

## 条件与成本

| 实验管理中的名称 | 实验 ID | 配置差异 |
|---|---|---|
| A · 清华园 48h v2 · 单轮对照 | `stage10a-48h-a-v2` | 省略 `cognition`，沿用 Stage 7.1 整场共享预算（已移除评分术语与动态便签写入） |
| B · 清华园 48h v2 · 多轮认知 | `stage10a-48h-b-v2` | `cognition = {"version":1,"budget_days":2}`，首个 24 小时累计上限 2,000，次日起 4,000，余量结转（去防御化提示词与自然对话修复；历史 `v1` 存档保留不覆盖） |

两组均为 `tsinghua-grid-v1`、17 人、hybrid、seed 7，每组上限 **4,000 次**，两组合计最多 8,000 次预算请求。输入和输出配置上限分别为 8,000 和 2,048 Token。额度覆盖规划、决策、发言、条件反思和失败尝试。到达可用上限后会回退规则。开跑前按供应商价格核对余额，别把冒烟额度当成正式额度。

[建实验脚本](../backend/app/stage10a_pair.py) 从预设的副本生成两份配置。原始配对逐字段只差 `cognition`。数据库中的实验标题和 ID 分开，人物主键全局唯一，因此录入时成对分配不同的 ID，重映射关系和主持人。脚本按姓名校验人物、出生格位、规则作息偏移、学习及休闲目的地、活动和其余配置。Run 内部名称相同，**对照用实验 ID，配对人物用姓名**。同一 seed 不保证模型采样、响应延迟和并发顺序相同。B 包含分日预算，结论只适用于整个开关的效果。

## 正式开跑

1. 在服务器项目目录打开终端。下面的命令使用现有后端凭据，先核对六项服务、空闲状态和模板。`install` 以单个事务补齐不存在的模板，已有模板应均为 `unchanged`。若提示冲突，保留人工编辑，先查差异。`preview` 仅打印建库前的配置。

```sh
dc() { sudo -n docker compose "$@"; }
dc ps
dc exec -T postgres psql -U campus -d campus -Atc "SELECT count(*) FROM runs WHERE status='RUNNING'"
dc exec -T api python -m app.stage10a_pair install
```

2. 确认运行数为 0，决定开始付费实验时才在服务器启用模型。仅重建调用模型的 cognition 服务，保持 BYOK 与向量模型关闭。以下命令不会写入环境文件。两组之间保持相同服务和参数，不同时启动其他 Run。

```sh
sudo -n env LLM_ENABLED=true BYOK_ENABLED=false EMBEDDING_ENABLED=false docker compose up -d --no-deps --no-build --pull never --force-recreate cognition
dc exec -T cognition python -c 'from app.config import Settings; s=Settings(); assert s.llm_enabled and s.llm_api_key.get_secret_value() and not s.byok_enabled and not s.embedding_enabled; print(s.llm_model,s.llm_max_retries,s.llm_max_concurrency)'
```

3. 打开工作台的「实验管理」，从「打开已保存的实验」选择 A。等模型设置加载完成，确认服务器模型、关闭单轮对照、17 人、8 项活动、60×、4,000。直接点「创建并进入校园」，避免编辑或重新保存。复制地址 `#live/` 后的 Run ID。通常自动校验，仍为草稿时点「校验配置」。点「启动」才开始计时。开局观察预算是否开始消耗，并查监控是否有成功的模型决策。若全是规则或连续报错，先暂停，保留现场。
4. 两组均**无需 PublishNotice**，不临时改期、关闭地点或手动安排约见。观察时避免打开「菜单」，它会请求暂停。暂停、故障、重启或误操作都应记录实际校园时间与事件序号。若另做通知干预，另建一对 Run，提前固定内容、接收人姓名和校园时间，按各组 ID 映射，记录送达情况。
5. 09-09 05:55 开始盯表，06:00 打开「菜单」确认已暂停，再选「结束实验」并确认。记录实际末时刻，过界时分析截取两组共同窗口 `0 ≤ sim_time_ms < 2880000`，未覆盖的夜晚和在途动作单列。保存 A 后，选择 B 重复步骤 3–5，核对开关开启、预算日数 2。两组均保留在历史回放中，切勿删除。
6. 正式测试结束或中途退出时先暂停或停止实验，再恢复待机并检查运行数。下一次继续前重新确认开关。

```sh
sudo -n env LLM_ENABLED=false BYOK_ENABLED=false EMBEDDING_ENABLED=false docker compose up -d --no-deps --no-build --pull never --force-recreate cognition
for service in api cognition; do
  dc exec -T "$service" python -c 'from app.config import Settings; s=Settings(); print(s.llm_enabled,s.byok_enabled); assert not s.llm_enabled and not s.byok_enabled'
done
dc exec -T postgres psql -U campus -d campus -Atc "SELECT count(*) FROM runs WHERE status='RUNNING'"
```

## 两天都要看的时间点

| 校园时刻 | 观察与核对 |
|---|---|
| 06:00–09:00 | 起床、洗漱，06:30 起早餐。分开检查打餐台和餐桌的行动开始、中断与完成。 |
| 09:00–10:30 | 大礼堂，沈知行讲青枫院材料。记录首次加入、实际开讲、孙可等人的在场与可见发言。 |
| 11:00–13:30 | 午餐。第二天按李沐和王悦真正谈妥的地点与时间找会面及校稿证据。 |
| 14:00–15:15 | 清华学堂，陆明远谈模拟。检查听众能否把材料、模拟和自己的推论分开。 |
| 16:00–17:00 | 紫荆咖啡角，自由交流。找校报合作的双向对话、跨日承诺、是否主动提醒及后续修订。 |
| 17:00–19:30，19:00–20:15 | 晚餐与林夏的荷塘诗会有重叠，核对迟到、错过及理由。 |
| 21:00–次日 06:00 | 晚间洗漱、返寝、床位睡眠、中断。09-08、09-09 各 04:00 切换规划周期，查醒后首次实际规划、条数与执行。 |

04:00 是周期边界。睡眠期间不会被强制唤醒，第二个 04:00 到终点只有两小时。初始规划与两次跨界分别列出，终点仍在睡眠的标为观察不足。检查反复移动、长期空闲要结合移动距离、等待时长、预算耗尽、排队和失败原因。

### 怎样判断记忆效果

- **来源与整合**。沈知行独有的初始材料是西窗斜纹、南窗直纹。陆明远的模拟只显示斜纹傍晚降眩光。两条线索合起来支持对西窗的预测。以实际发言和可见收件人为准，区分直接听到、后来转述、自行推断与无来源断言。没有听过两场的角色不能直接算作整合失败。
- **跨日约定**。先查送达的原话，确认日期、地点和对方回应，再核对次日提醒、出发、相遇和实际校稿。只表达意愿、提醒已触发、到达地点分别记录。A 也检查实际行为，无内部承诺记录不等于没赴约。
- **印象与打断**。看同一对人物多次互动前后的判断和行动，追溯不同来源。检查陈宇制表等任务被交谈打断后是否恢复、合理改期或遗忘。没有发生打断就记录无样本。两组均先按可见事件判断，再用 B 的个人修订解释。保留反例、机会分母与事件序号，不用内部条数替代效果。

## 保存与分析

运行、事件、任务、模型审计、记忆与认知修订在 PostgreSQL 卷中持久化。两组结束后等任务结算，核对 `reserved=0`，不要删除存档或清空卷。记下每组 ID、服务版本、模型别名、开始与结束时刻以及异常情况。可在服务器项目目录执行以下命令为每组分别导出。将 `RID` 替换为地址栏中的真实 ID。

```sh
umask 077
RID='替换为本组RunID'
dir="$HOME/stage10a-results/$RID"
mkdir -p "$dir"
dc exec -T api python -m app.diagnostics report "$RID" > "$dir/diagnostics.json"
dc exec -T api python -m app.stage10a_report "$RID" > "$dir/summary.json"
dc exec -T api python -m app.stage10a_report "$RID" --evidence > "$dir/evidence.json"
python3 - "$dir" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
s = json.loads((p/'summary.json').read_bytes())
d = json.loads((p/'diagnostics.json').read_bytes())
e = json.loads((p/'evidence.json').read_bytes())
assert s['run_id'] == d['run_id'] == e['run_id'] == p.name
assert s['matches_template'] and s['seq'] == e['seq'] and s['accounting']['reserved'] == 0
print(s['status'], s['campus_time'], s['sim_time_ms'] - s['target_ms'], s['accounting'])
PY
```

[分析脚本](../backend/app/stage10a_report.py) 在可重复读的只读事务中取数，无模型调用。`summary` 按从开局起每 24 小时和角色列出完成的洗漱、三餐、睡眠、规划、打断、连续同目标移动及认知状态计数。`activities` 给出首次加入相对分钟和发言序号。`counter_then_table` 只认同一供餐窗口内先后完成的两次 `meal`，其余活动类型、跨供餐窗口及非标准地点需人工复核。`accounting` 按调用阶段报告耗时与已知 Token，缺失用量单列。汇总覆盖完整存档，超时部分用明细筛除。

`evidence` 增加配置、按序事件选取字段、记忆及来源、个人事项修订、任务和调用。用 `calls.job → jobs.job`、`jobs.command → events.cause`、`memories.event → events.id`、`revisions.refs → memories.id` 追溯决定与证据。记忆重要度为导出时终值，历史值在回放中按事件序号核对。两个 JSON 报告都不替代原库。明细含模拟私聊与个人判断，限私下分析，勿提交仓库。不必开启原始模型输出采样。
