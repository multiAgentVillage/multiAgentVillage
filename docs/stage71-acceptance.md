# Stage 7.1 清华园工作台与美术升级验收记录

**结论：Stage 7.1 本地施工、离线回归与人工美术/工作台验收已通过（负责人 2026-12-22 确认）。** 个人密钥功能按 §4.2 保持 `BYOK_ENABLED=false` 默认关闭（待独立 PG/Redis 与完整 Worker 隔离联调及 `alembic check` 核验后再按需开放）。基线为 `main@2e2c07d`，施工分支为 `feat/stage7-1-campus-visuals`。本记录配合[路线图](current-roadmap.md)、[冻结契约 §4.2](v4-contracts.md)和[素材登记](THIRD_PARTY_ASSETS.md)阅读。零数据库迁移（head 维持 `0005_memory_embeddings`），无远程操作、真实模型请求或历史数据改写，未进入 Stage 8–10。是否合并分支及关闭 Issue #4 由负责人决定。

## 最终验收结论（2026-12-22）

|验收事项|最终状态与证据|
|---|---|
|美术与工作台人工复核|**已通过（负责人确认）**。完成 qa2/qa3 与终轮返工：9 盏暖浅灰路灯草坪落脚、18 张床（含 302 两张横床）数据驱动精准躺卧与 `Zzz` 对齐、全套 2px 阶梯像素对话气泡/64×26px 远景迷你泡/头顶微章/双层 RPG 像素标签详情、睡眠/发言/全景降噪、事件与记忆隐藏原始调试追踪串、回放日程直读客户端投影与记忆零闪烁刷新、配置中心主按钮高对比修复及 v3 人物增删（清华园上限 18 人）。|
|真实记录回放|**已通过**。通过本机只读入口加载 Phase 2 留存的清华园实验（1,440,058 ms，5,624 条事件），完成昼夜光影、路灯、床位躺卧、像素气泡与回放日程/记忆行为复核。|
|最终本地自动化回归|**全通过**。Hana v5 全量编译与 `verify_hana_motion.py`（832 坐/打盹帧、18 床×26 角色躺卧、留声机 8 帧、暖炉 4 帧、19 光照遮罩）；前端 `typecheck`、62 项 Node 单测与生产构建；后端离线 `439 passed, 20 skipped, 0 failed`（本轮终审未改动后端源码）；`workbench_check.py`、`visual_matrix.py qa3`（8 机位×9 时刻、129 使用位、冻结/回退/回放一致、0 画布泄漏、Canvas 2D）及无头 Chrome 专项断言全绿。|
|保留门禁与后续项|独立测试库（PG）、隔离 Redis、完整 `cognition` Worker 的 BYOK 持久化/日志防泄漏全链路联调、`alembic check` 核验与真实供应商实测尚未在隔离环境执行，故 `BYOK_ENABLED` 保持默认关闭；qa3/终版未重跑 60s 性能长测（保留下方 qa2 短测与早期长测数据及限制说明）。|

## 验收返工复核

在本机浏览器打开[画面对照页](../frontend/scripts/review.html)。界面取自生产构建及本地模拟数据，地图取自隔离的合成场景，点击可查看原尺寸。[路灯对照](../frontend/scripts/review.html#lamps)默认打开 23:10 全景，昼夜页对比 qa2 与 qa3，家具页对比 qa 与 qa3。受限画面的审美验收由授权用户在本机完成。

|反馈|返工与复核|
|---|---|
|1、2、3、4|按负责人定案采用简中 10 点阵，正文 20px。菜单不再显示季节题字，选择模板和编辑拆开。配置收为三组，左侧加入荷塘插图。编辑输入与正文统一使用 20px 像素字，密集名牌和时间读数使用 16px。|
|5、6|存档抽屉及表格使用深青灰，回放轨道为 3px 单线。浏览器检查回放上方、侧边、镜头、标签及按钮无底色、边框或盒阴影。390、1024、1280、1440、1920、2560 宽度下操作与轨道未相互覆盖。|
|7|留声机 8 帧取透明轮廓并集，池石改用完整单格。暖炉取同款独立序列，4 帧炉膛以外字节一致。补齐主菜单瀑布。|
|8|26 套角色共 832 帧坐姿与打盹检查无空白断行，脚底 6 像素逐帧一致。129 个家具位投影通过。Canvas 2D 核验咖啡角 3 个座位四个相位使用完整 40×40 源帧，屏幕锚点稳定。|
|9、10|9 盏实体路灯按路侧错落放置。19 个房间按真实墙体和门洞烘焙遮罩。抽检研博 201 北墙、门洞及辅导员 101 侧门衰减，通过单调性及相邻采样差检查。|

qa2 返工后重新执行前端类型检查、61 项单测和生产构建，后端 439 通过、20 跳过、0 失败、0 取消选择。八机位九时刻、冻结、回退定位、回放一致和 Canvas 2D 均通过。20 次重挂后旧画布存活 0。六场景分别短测 10 秒，59.9–60.0 FPS，帧间隔 P95 均为 16.9ms。下方长测保留原版本及限制，本次返工没有重跑长测。

### 路灯分布、配色与草坪定位（qa3）

9 盏路灯移至荷塘西岸、图书馆前路、石桥附近、礼堂前、宿舍西侧、宿舍与食堂之间、学堂与照澜园附近及二校门前的路缘。按灯座坐标计算，最近两灯间距从 6.71 格增至 12.73 格。构建时检查灯脚位于邻接道路的草坪格中心，避开墙体、水域、碰撞和家具占用，前端回归检查 9 盏、东西覆盖及最小 12 格间距。终版灯体（`GardenScene.ts` 的 `buildLamp`）采用与 Hana 石桥、树木统一的 `#2f3b3d` 1 像素深青炭外勾线与暖灰石柱配色，保持灯位不变。上文性能数据来自 qa2。

### 终轮收尾修订（1A + 2A + 3B 与工作台体验，已验收）

按负责人复核反馈完成以下修订、重编 Hana v5 与生产构建并获验收通过：

- **对话气泡、微章与标签详情像素风格统一（1A + 3B）**：全景档（`zoom < 0.69`）私聊气泡收束为 `64×26px` 单行 `•••` 迷你小泡（三点居中完整显示、零裁切，悬停纯文本提示完整说话人与正文，点击仍打开记录）；中近景对话气泡、远景迷你泡、头顶微章、重叠人数角标与悬停标签详情（`.pixel-activity-tooltip` 及 Ant Design Tooltip）全部采用多阶圆润像素九宫格框（3–4 阶 `2px` 像素圆角，零抗锯齿圆滑边、零锐角，标签详情为深青黑+暖金双层 RPG 像素圆角框配像素指针）。
- **头顶徽章降噪去重**：移除 `.pixel-emoji-badge` 的 7 层重黑 `text-shadow` 并轻降饱和度（`saturate(0.8)`）；启用睡眠去重（`is_sleeping` 隐藏 `😴`）、发言去重（弹气泡时隐藏头顶标）与全景降噪（`zoom < 0.69` 仅保留主持人与选中角色）；`.occupants` 重叠计数恢复为 `11px` 深青底浅金字像素角标。
- **床位躺卧精准对齐（2A）**：`scripts/hana_motion.py` 与 `scripts/build_hana_skin.py` 在编译 `skin.json` 时按全部 18 张床（16 竖床 + 302 下排 2 横床）真实未着色枕头与床垫像素并集导出精确 `sleep` 锚点及 `sleepBox`/`bedBox`；`CampusPhaserScene.ts` 以 `origin(0.5, 0.60)` 对齐该锚点并同步校准横/竖床 `Zzz` 飘出起点。`verify_hana_motion.py` 校验全部 18 张床 × 26 角色 × 4 帧均落在床框内，彻底修复 302 横床下移 10.6px 压床框问题。
- **配置中心人物增删与活动按钮优化**：修复「活动安排」主按钮 `＋ 添加活动` 文字被 `.activity-row span` 覆盖导致撞色的问题（统一深松青文字 `#1b312e` 配嫩绿阶梯主按钮，新增/复制后自动展开）；「人物管理」对 v3 模板开放人物增删（清华园上限 18 人、旧小镇 25 人、最低 1 人，W2 保持固定 8 人），补齐姓名编辑、新增自动分配空床位（第 18 人自动落位 `dorm-303-beds`）与未占用外观、删除自动清理悬空关系并移交主持型活动主持人，且实时同步至「活动安排」主持人列表。
- **事件/记忆去噪与回放零闪烁**：隐藏事件时间线的 `来源 cmd-...` 与记忆列表的 `来源事件 <UUID>` 等调试追踪串（仅保留 DOM `data-*` 属性），固定 `跳至此刻` 不折行；回放「日程」优先直接消费客户端事件投影 `replay_schedules`（零请求、零转圈，离线回放也实时可见）；回放「记忆」正向播放时保留 `seq <= currentSeq && timeMs <= currentTimeMs` 的历史数据静默刷新（仅向后拖动或切角色时清空以严守防剧透），并按需请求且遇 404 自动停止重试。
- **侧边详情升级为可拖动/可调宽半透明浮窗与统一深色像素滚动条**：`.folio` 保持原版高沉浸半透明深松青底色（`rgba(33, 51, 53, 0.84)`）与阶梯像素圆角（无突兀粗外框），支持按住标题栏在视口内自由拖动（双击标题栏复归右上角默认位置，且下拖时自动约束最大高度确保底框与滚动条始终可见）及拖边调节宽度（`300–540px`）；收敛浮窗内部列表滚动边界（`.memory-list` / `.agent-scroll-box` / `.timeline-scroll-box` 统一交由 `.folio-body` 单轨滚动，彻底消除记忆/日程/人物页双重滚动条）；同步更新 `CampusPhaserScene.ts` 的相机边缘滚动余量与气泡避让区域（`folioRect`）；全局统一替换浏览器原生白色滚动条为 `10px` 深色像素风滑块（`0` 原生白像素实测核验）。
- **本轮回归**：`build_hana_skin.py --full`、`verify_hana_motion.py`（832 坐/打盹帧 + 18 床×26 角色 + 19 光照遮罩）、前端 `typecheck + 62 tests + build`、`workbench_check.py`、`visual_matrix.py qa3`（8 机位×9 时刻、129 使用位、冻结/回放一致、Canvas 2D、0 泄漏）及无头 Chrome 专项断言（含浮窗拖动、双边调宽、双击复归与深色像素滚动条像素检查）全部通过。

## 入口与功能对照

原实验编辑器的模板、已存配置、角色、日程、活动、时钟与预算移入配置中心。创建和校验成功后在校园顶部手动启动。原运行列表移入实验管理的运行存档，历史入口提供只读列表。原控制条分为顶部常用操作与系统菜单。原人物、地点、通知、事件、活动、监控移入左侧导航和右侧详情。回放可从菜单或监控进入，回放监控可返回实时。右下角保留镜头与标签控制。

下表按获批方案将 54 项产品与美术要求、2 项凭据决定整理为 56 个核查点。编号为本表索引，原追问逐题文本未随施工计划提供，不反向猜测字母选项。最后两项对应第 59 题 A、第 60 题 B。路径默认相对 `frontend/src/features/workbench/`，场景模块位于其 `map/` 下。实现位置与测试覆盖分开记录。

|序号|决定与验证对象|实现入口|
|---|---|---|
|01|普通访问进入游戏菜单，支持四个入口|[App](../frontend/src/App.tsx)|
|02|展示校园不创建运行，离开后卸载|MenuVista.tsx|
|03|显示后台运行和预算提醒|App.tsx 的运行列表|
|04|设置阶段和观察阶段分离|ExperimentEditor.tsx、Workbench.tsx|
|05|浏览器返回、刷新恢复明确的运行和回放地址|App.tsx、ui-store.ts|
|06|离开提醒与请求标识复用|ExperimentEditor.tsx、session.ts|
|07|配置按模块组织，底部保存与创建|ExperimentEditor.tsx|
|08|保留模板和历史实验管理|ExperimentEditor.tsx、RunArchiveDrawer.tsx|
|09|像素人物、记忆、目标与日程编辑|ExperimentEditor.tsx、experiment-draft.ts|
|10|10 点阵、20px 正文，深青灰、暖白、嫩绿与浅金，无清华紫|[主题](../frontend/src/styles/garden.css)、providers.tsx|
|11|活动按时间排序并保留冲突检查|ActivityEditor.tsx|
|12|保存、创建草稿、自动校验、手动启动|ExperimentEditor.tsx、RunControls.tsx|
|13|地图覆盖视口，浮动控制和可收起详情|Workbench.tsx、CampusMap.tsx|
|14|常用状态和专业指标分层|Workbench.tsx、RunMetricsCard|
|15|统一表单、按钮、头像框和弹窗|garden.css、providers.tsx|
|16|键盘导航、表单避让、减少动态效果和窄屏适配|RunControls.tsx、garden.css、GardenScene.ts|
|17|系统菜单请求暂停，回执与状态共同决定后续操作|RunControls.tsx、control-state.ts|
|18|仅恢复本次菜单主动暂停的运行，回放控制仅在本地生效|RunControls.tsx、Workbench.tsx|
|19|新版 Hana v5 外置加载，旧入口继续可读|asset-registry.ts、vite.config.ts|
|20|授权素材、图集和截图仅本地保留|[构建脚本](../scripts/build_hana_skin.py)、.gitignore|
|21|拆层并还原第一帧，防止重绘与空洞|[图集脚本](../scripts/hana_motion.py) 的 verify_layers|
|22|26 人物身份与原调色、发型规则一致|compile_hana_character_sheet|
|23|四向原生待机，脚底稳定、相位错开|characters、frameAt、phase|
|24|荷花与水草按独立文件和行提取序列|motion_frames、transfer_motion|
|25|水面、瀑布和局部水花|CampusPhaserScene.ts、GardenScene.ts|
|26|只动树冠与花丛局部|motion_frames|
|27|银杏叶、入夜萤火和水面反光|GardenScene.ts|
|28|钟摆、壁炉和唱机动画|scene_data、GardenScene.ts|
|29|实时、回放、菜单分别掌握时间|motion-engine.ts、MenuVista.tsx|
|30|暂停、断线、终态冻结世界，跳转后重取帧|CampusPhaserScene.ts、garden-time.ts|
|31|校园倍率只换算一次，缺少时钟保持日间|campusMinute|
|32|七时段连续色彩、午夜闭合|sunlight|
|33|世界层、遮挡、光照与 DOM 分层|PHASER_DEPTH、GardenScene.ts|
|34|19 个室内分区约束光照|scene_data、GardenScene.ts|
|35|非对称路灯、窗灯与门洞散射|lighting.posts、room_masks、GardenScene|
|36|公共建筑照明结合在场人物及活动|roomPower|
|37|宿舍无人、全睡、混住与全醒独立处理|roomPower、清醒者局部照明|
|38|树木与地标随日照变化投影|GardenScene.ts|
|39|真实睡眠优先，移动、落座、待机分流|CampusPhaserScene.syncSprites|
|40|18 张床按床头方向绘制，睡眠闭眼和呼吸|characters、bed_head|
|41|76 椅、12 礼堂席、11 沙发、12 长椅的抬高与局部裁切|poses、syncSprites|
|42|打盹、近景 Zzz、预计醒来仅供展示|syncSprites、人物档案|
|43|主持人和真实参与者徽章，公开发言和收件人沿用事实|MapOverlayLayer.tsx、ActivityDetails.tsx|
|44|私聊 4.5 秒、公开 10 秒，每位说话者只留最新有效消息|bubble-state.ts|
|45|视野先筛选，容量随空间变化，优先选中与公开发言，最多 8 个|bubbleCapacity、bubble-layout.ts|
|46|全景图标、区域摘要、近景正文，点击打开记录，纯文本展示|speechTier、MapOverlayLayer.tsx|
|47|名牌分级与悬停，重叠群组可展开|nameplate-layout.ts、sharedPositions|
|48|脚底光圈、头顶标记、地点定位高亮|CampusPhaserScene.ts|
|49|拖动、滚轮缩放、柔和跟随及面板补偿|CampusPhaserScene.ts、CampusMap.tsx|
|50|标准、轻量、纯净三种显示方式|Workbench.tsx、garden.css|
|51|单线校园时间轴与悬停事件标记|replay/ReplayPlayerBar.tsx|
|52|倍速、跳转、同毫秒事件序号定位|replay/useReplayController.ts、replay-projector.ts|
|53|向后拖动取消旧请求，按时间及序号约束未来内容|useReplayController.ts、EventTimeline|
|54|长记录后端定位，回放复用视觉帧并保持零模型调用|useReplayController.ts、motion-engine.ts|
|55|会话默认复用个人 Key，可清除、替换、重绑，运行独立隔离|PersonalModel.tsx、[会话接口](../backend/app/api/model_session.py)|
|56|三供应商固定预设，按运行路由并保留预算与降级|[内部网关](../backend/app/infrastructure/providers/personal.py)、cognition.py、decision_service.py|

## 本地验证

|验证|通过|失败|跳过|取消选择|说明|
|---|---:|---:|---:|---:|---|
|后端 pytest|439|0|20|0|禁用真实 PG 和 Redis，Starlette 的 anyio 别名弃用警告 1 项|
|前端 Node 测试|62|0|0|0|含本地 v5 清单、18 张床躺卧锚点、129 个位置及 v3 人物增删核验|
|TypeScript、Vite|均成功|0|无|无|入口与 Phaser 块大于 500 kB，保留构建提醒|

- [工作台自动化](../frontend/scripts/workbench_check.py) 使用真实生产前端和本地模拟 API，拦截 HTTP 与 WebSocket。覆盖创建回执丢失后同 ID 重试、校验后手动启动、菜单暂停和恢复、原暂停状态返回、复用个人配置、浏览器存储中无测试 Key、回放不访问模型接口。预期的模拟 503 在该脚本内单独处理。
- 1280×720、1440×900、1920×1080、2560×1080、390×844 下画布覆盖视口，未见页面横向溢出，检查了面板及三种模式的切换。未发现未捕获异常。
- [画面矩阵](../frontend/scripts/visual_matrix.py) 在全景、二校门、礼堂、荷塘、图书馆、食堂、宿舍和银杏道路各取 9 个时刻。每个机位得到 9 个不同画面。断线、暂停、回退再定位、实时与回放同刻的画布比对一致。所有 129 个使用位都有可见的人物投影。保留本地截图 103 张，其中 72 张为时段对照，31 张为家具组定位。该检查验证坐标与取帧，闭眼效果、坐卧遮挡、夜间可读性与美术观感留给有授权的本地人工审阅。
- 早期基准中，20 次卸载再进入后，旧画布弱引用存活 0，当前画布 1。CDP 强制回收后的 JS 堆依次为 11559860、13977388、14455464、14632348、14727412 字节，净增约 3.02 MiB，低于 30 MiB 门槛。未测 GPU 显存。禁用 WebGL 后，浏览器也能通过 Canvas 2D 初始化并冻结校园画面。
- Hana v5 本地编译校验 70 个独立放置点。将首帧重新叠回后，底图与前景各通道差异为零。未上传或公开任何原图、派生资源或截图。

## 性能对照与限制

[采样脚本](../frontend/scripts/visual_check.py) 在本机无头 Chrome 的 WebGL 路径运行，视口 1440×900，允许 SwiftShader。基线和施工版各 6 个场景，每场景连续采三轮，每轮预热 15 秒，记录 60 秒，表中取三轮中位数。原始数据在本机 frontend/test-results 下的 before/perf.json、after/perf.json 和 qa/smoke.json。三组均无页面异常或资源请求失败。

|场景|平均 FPS 前 / 后|帧间隔中位数前 / 后 ms|P95 前 / 后 ms|最终短测 P95 ms|
|---|---:|---:|---:|---:|
|17 人全景|60.0 / 60.0|16.7 / 16.7|16.9 / 16.9|16.9|
|17 人礼堂|60.0 / 60.0|16.7 / 16.7|16.9 / 16.9|17.0|
|荷塘近景|60.0 / 60.0|16.7 / 16.7|16.9 / 17.0|17.0|
|夜间宿舍|60.0 / 60.0|16.7 / 16.7|16.9 / 17.0|16.9|
|17 人回放|60.0 / 60.0|16.7 / 16.7|16.9 / 17.0|16.8|
|25 人小镇|60.0 / 60.0|16.7 / 16.7|16.9 / 17.0|16.9|

长测两组的帧间隔中位数变化为 0%。这是同机合成地图夹具的 `requestAnimationFrame` 间隔，不能代表真实 GPU 完成耗时、联网负载或整场实盘帧率。长测使用 P6 快照，礼堂发言事件覆盖最初约 90 秒，旧回放夹具在 180 秒结束，第三轮包含静止片段。早期夹具中前九名角色使用了带前导零的资源标识，解析到默认外观。后续已修正角色标识、回放上限、取景、局部光照和拆层配色。最后一列在修正后的版本上每场景补测 10 秒，结果为 59.9–60.0 FPS。未单独长测夜间全景或持续满载发言，不能据此认定所有性能目标都已达成。

## 个人密钥门禁

默认关闭。单 API 进程保管内存凭据，认知 Worker 通过独立服务身份访问。部署配置见 [.env.example](../.env.example)，只向 API 与 cognition 注入 BYOK 服务令牌。启用时将 `BYOK_ENABLED` 设为 true，`BYOK_SERVICE_TOKEN` 使用独立随机后端令牌，长度至少 32，两个进程保持一致。设置精确的 `BYOK_ORIGIN` 和私网 `BYOK_INTERNAL_URL`。本机直连开发使用回环地址。非本机必须配置 HTTPS，确保受信代理向 ASGI 传递正确协议，默认 HTTP Compose 无法直接视为 HTTPS 部署。禁止在 VITE、代理日志或持久化中记录请求正文、Cookie、服务令牌或供应商凭据。

[安全测试](../backend/tests/test_stage71_personal.py) 使用 ASGI、模拟数据库及 MockTransport，覆盖两会话并发、替换后老运行隔离、无权控制、凭据版本冲突、来源与 CSRF、HTTPS Cookie、空闲过期、重建保管实例后重绑、清除、401、额度不足、回显拦截和重复预留调用拒绝。规划、普通决策和公开发言均经预留，模拟失败结算每笔一次。缺失凭据时模拟服务器调用为零，个人检索未绑定外部 Embedding。客户端只发送预设标识，预设为 deepseek-flash、gpt-5.4-mini 和北京地域 qwen-plus。输入不会触发探测请求。检查生产构建 JS，测试凭据标记、后端服务令牌变量名与内部身份请求头名均为 0 命中。

另行在本机回环地址启动独立 Uvicorn 子进程，测试进程使用实际 PersonalGateway 发送两次并发请求。两次共享同一预留 ID，只放行一次，另一次被拒绝，返回结果中无密钥。此测试中数据库和上游供应商仍为模拟实现。

PG/Redis、完整认知 Worker 与真实数据库联调、持久化记录及运维日志全链路扫描尚未完成。没有可用的隔离数据库，未执行 Alembic upgrade/check。迁移头保持 `0005_memory_embeddings`。真实供应商鉴权、计费、输出质量均未测试。个人密钥安全门禁仍待上述隔离联调确认，保持默认关闭。服务器与个人付费调用均需另行授权。

## 复现

在具有本地授权包、Pillow、Playwright 和 Chrome 的开发机执行。后端全量异步测试须在获准的 Windows 沙盒外或隔离容器执行。

```powershell
Set-Location D:\SEProject
python -X utf8 scripts/build_hana_skin.py --full
python -X utf8 scripts/verify_hana_motion.py
$env:RUN_POSTGRES_TESTS='0'
$env:RUN_REDIS_TESTS='0'
.\.venv\Scripts\python.exe -m pytest backend/tests -q
Set-Location frontend
npm run typecheck
npm test
npm run build
python -X utf8 scripts/workbench_check.py
node scripts/build-visual.mjs qa3
python -X utf8 scripts/visual_matrix.py qa3
python -X utf8 scripts/visual_check.py qa3 quick
```

本轮本地证据位于 `frontend/test-results/qa3/evidence/` 与 `frontend/test-results/pixel-ui/`。构建 qa3 会刷新 qa3 目录，保留人工检查所需的受限截图时先在受控本地另存。性能长测在对应版本上分别以 before 和 after 替换 qa3，省略 quick。基线需使用 2e2c07d 的源码和 v4 资源，仅带入测试夹具。不要在施工副本上覆盖已有基线。
