# 第一周交接：角色日程和地图动画

## B 在浏览器改出一次不同的行动

1. 打开工作台，点击「打开校园模板」。在「角色配置」选择陈宇，修改简介、兴趣、目标或起点。日程使用仿真毫秒。
2. 先保留默认日程 5000 毫秒 → 活动室。点击「保存实验」「创建运行」「校验配置」「启动」。在地图和时间线确认出发与到达，记录当前运行 ID。
3. 回到同一实验，将陈宇改为 8000 毫秒 → 图书馆，再次保存并创建新运行。等到「到达」事件出现，核对目的地和时间。切回第一次运行，旧快照仍保存当时的活动室日程。
4. 新增日程后保存一次，服务端会分配 `schedule_id`。之后继续编辑该条的时间或目的地，页面会沿用返回的 ID。

角色的时间与目的地由日程和校园路线决定。简介、兴趣、目标可以作为场景设计输入，它们对社会决策的影响在后续模型阶段接入。

| 实测运行 | 陈宇从教学楼出发 | 预计结束 | 实际到达 | 出发 / 到达延迟 |
| --- | ---: | ---: | ---: | ---: |
| [默认 5000 → 活动室](evidence/chen-default-run.json) | 5234 ms | 15234 ms | 15256 ms | 234 / 22 ms |
| [修改 8000 → 图书馆](evidence/browser-results.json) | 8004 ms | 16004 ms | 16030 ms | 4 / 26 ms |

两次运行共享实验中的角色 ID，分别保存自己的实验快照。数据库已核对两次运行的目的地字段。[快照对照与任务因果记录](evidence/final-recovery.json)

## C 接入地图和动画

- 地点、路线和 8 名角色的初始地图来自 `GET /runs/{run_id}/state`。当前动作提供 `segments`、`started_at_ms`、`ends_at_ms`。地图用仿真时间选择分段，再按该段折线的长度插值。
- 从 [AgentSprite.tsx](../../frontend/src/features/workbench/AgentSprite.tsx#L6) 替换角色视觉组件。组件收到角色、是否被选中和 `idle / moving / paused / disconnected / stopped` 五种动作展示状态。贴图或 CSS 动画可消费这些状态。
- 地图底图、路线和覆盖层位于 [CampusMap.tsx](../../frontend/src/features/workbench/CampusMap.tsx#L48)，视觉样式在 [global.css](../../frontend/src/styles/global.css)。几何插值在 [map-motion.ts](../../frontend/src/features/workbench/map-motion.ts#L21)，事件同步在 [useEventFeed.ts](../../frontend/src/features/workbench/useEventFeed.ts)。制作贴图时可仅编辑视觉组件和样式。

实测样本使用运行 `f9c2dcc1-7be1-4a49-80a1-3f31a2f89d64`、角色 `agent-ccbe2041c3eb4a82931e6935153349b7`、动作 `action-bb3315f51ecf44e190820f7562762753`。JSON 中的 `states` 为五次真实 API 响应，`events` 包含连续的 seq 1–37。暂停与继续事件均发生在 6738 ms。继续后的状态样本在 6970 ms 读取，因此坐标已有少量变化。[同一运行的状态和事件 JSON](evidence/chen-default-run.json)

| 样本键 | 权威状态 | 采样仿真时间 | last_seq | 陈宇位置与动作 |
| --- | --- | ---: | ---: | --- |
| stationary | DRAFT | 0 ms | 0 | 教学楼 (100, 100)，action=null |
| moving | RUNNING | 5234 ms | 22 | 教学楼 (100, 100)，同一 MOVE 刚开始 |
| paused | PAUSED | 6738 ms | 23 | (175.2, 87.968)，同一 MOVE 冻结 |
| resumed | RUNNING | 6970 ms | 24 | (186.8, 86.112)，同一 MOVE 继续 |
| arrived | RUNNING | 15509 ms | 37 | 活动室 (600, 100)，action=null。到达事件发生于 15256 ms |

途中停止样例来自另一条运行，见[浏览器停止证据](evidence/browser-stopped.png)与同一记录的 `runs.interrupted`。角色保留最后插值坐标，地点和当前动作置空。[浏览器结果](evidence/browser-results.json)

固定设计样例用于离线制作和先行对齐，使用契约第 9 节的理想 5000–15000 ms。以上表格与 JSON 使用最终隔离环境的实测时间。[固定设计样例](contracts.md#9-c可直接使用的固定mock)
