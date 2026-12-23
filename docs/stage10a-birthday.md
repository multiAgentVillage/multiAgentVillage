# 清华园惊喜生日会 · Stage 10A 直观对照实验手册

本实验以**纯配置**方式（不新增系统动作、不把生日会写入 `activities`）在清华园 17 人全核心 24h 作息上检验 Stage 10A 的多轮认知连续性、信息路由、保密与跨夜赴约能力，同时通过每日“独立 + 重叠”常规活动检验角色按个人兴趣自主择场。

## 1. 匹配对照模板

| 实验名称 | 实验 ID | 多轮认知配置 | 预算上限 |
|---|---|---|---|
| A · 清华园惊喜生日会 v2 · 单轮对照 | `stage10a-birthday-a-v2` | 省略 `cognition`（单轮基线） | 3,600 次（整场共享） |
| B · 清华园惊喜生日会 v2 · 多轮认知 | `stage10a-birthday-b-v2` | `cognition={"version":1,"budget_days":2}` | 3,600 次（首日上限 1,800，余量结转次日） |

- 两份模板也可在前端工作台「实验设置 → 打开已保存的实验」中打开，随时用 **「多轮认知记忆」** 下拉开关一键切换开/关，或在「人物管理」中自由调整 **人际关系**。
- **初始秘密设定**：
  - **寿星**：王悦（301 宿舍），仅知 9 月 8 日是自己生日，不知有惊喜派对；
  - **初始知情策划（2 人）**：李沐（301 同寝主策划，同屋保密 + 扩邀 + 找日常借口约王悦 `2026-09-08 19:00` 去紫荆咖啡角 + 见到王悦到场后 `aloud=true` 当众招呼大家庆生）、林夏（研博 202 协办，研博/老师/文艺圈扩散 + 保密 + 19:00 前到场并当众送祝福）；
  - **其余 14 人**：开局零剧透，保持原生兴趣、人设、关系与作息。
- **惊喜派对时间与地点**：`2026-09-08 19:00`，**紫荆咖啡角沙发座（`canteen-coffee-lounge`）**（两天全天零系统活动占用紫荆咖啡角）。
- **每日常规系统活动（2 独立 + 2 重叠，17:00 全部结束）**：
  - `09:00–10:15`（独立）：大礼堂建筑与园林讲座 / 古建测绘分享会（沈知行主持）
  - `14:00–15:15`（与荷塘场重叠 60 分钟）：清华学堂 AI 与系统研讨 / 智能硬件与算法沙龙（陆明远主持，吸引理工兴趣）
  - `14:15–15:30`（与学堂场重叠 60 分钟）：荷塘秋日诗歌与水彩写生 / 水景摄影与人文茶叙（林夏主持，吸引文艺兴趣）
  - `16:00–17:00`（独立开放）：大草坪秋日社团音乐与交流 / 午后漫步与社团交流（自由参与）

## 2. 服务器脚本一键启停对照（60× 约 39 分钟/组）

在服务器项目目录（`/home/ubuntu/campus-stage3-20261129`）中执行：

```sh
dc() { sudo -n docker compose -p campus-stage3-1129 -f /home/ubuntu/campus-stage3-20261129/docker-compose.yml "$@"; }

# 1) 核对无正在运行的 Run，并确认模板已就绪
dc exec -T postgres psql -U campus -d campus -Atc "SELECT count(*) FROM runs WHERE status='RUNNING'"
dc exec -T api python -m app.stage10a_birthday install

# 2) 开启真实模型（仅重建 cognition，不落盘改 .env，保持 BYOK/Embedding 关闭）
sudo -n env LLM_ENABLED=true BYOK_ENABLED=false EMBEDDING_ENABLED=false \
  docker compose -p campus-stage3-1129 -f /home/ubuntu/campus-stage3-20261129/docker-compose.yml \
  up -d --no-deps --no-build --pull never --force-recreate cognition

# 3) 依次自动运行 A 组与 B 组（到达 2026-09-08 21:30 自动优雅停机，并导出对比指标）
#    也可单独加 --group a 或 --group b 分批跑；或从宿主机运行 backend/scripts/run_birthday_ab.py --api-url http://127.0.0.1:58000
dc exec -T api python -m app.stage10a_birthday run \
  --group both \
  --api-url http://127.0.0.1:8000 \
  --target-campus-time 2026-09-08T21:30 \
  --out-dir /tmp/birthday-ab-results

# 4) 跑完立刻恢复待机关闭模型
sudo -n env LLM_ENABLED=false BYOK_ENABLED=false EMBEDDING_ENABLED=false \
  docker compose -p campus-stage3-1129 -f /home/ubuntu/campus-stage3-20261129/docker-compose.yml \
  up -d --no-deps --no-build --pull never --force-recreate cognition
```

## 3. 单独导出某局的生日会指标（只读，零模型调用）

```sh
dc exec -T api python -m app.stage10a_birthday analyze <RUN_ID>
```

输出字段覆盖：
- `propagation`：新增受邀知情人数曲线、总邀请次数、重复邀请同一人的组合；
- `secrecy`：对寿星王悦的剧透次数与原文、自然日常借口邀约记录；
- `convergence`：`2026-09-08 18:30~20:30` 紫荆咖啡角自发到场人数、王悦是否到场、庆祝类 `TALK` 与 `WAIT` 计数；
- `activity_interest_selection`：两日下午重叠时段理工 vs 文艺择场名单与兴趣吻合人数，以及早/晚独立场参加名单；
- `sleep_summary`：夜间正常回本人床位入睡情况。
