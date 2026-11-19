# 校园涌现 W2 前端工作台

W2 C线已实现模板配置、实验与运行管理、生命周期控制、二维地图、分段移动显示，以及原通知/事件/记忆流程。完整交付与真实联调待办见 `docs/stage4-w2/acceptance-C.md`，接线说明见 `docs/stage4-w2/integration-C.md`。

## 无后端演示

安装依赖并启动后访问 `http://localhost:5173/?mock=1`。页面黄色提示明确区分Mock与真实服务；不带参数默认使用真实 `/api` 与 `/ws`，不自动降级为Mock。Mock模块单独生成构建chunk。

1. 打开“模板与实验”，编辑名称、角色简介/兴趣/目标/起点及日程。
2. 保存实验，点击“新建运行”，依次“校验配置”“启动”。
3. 观察地图及角色计划；暂停、继续；发布通知并查看对应事件与角色记忆。
4. 停止需要一次确认，结束后只读。
5. 顶部按钮可对下一次**命令**注入响应丢失、409、拒绝或No-op，用于检查反馈。响应丢失后点击“重试原控制请求”，不会产生第二个命令。

固定列表包含DRAFT、READY、RUNNING、PAUSED、FINISHED、首次继续的重启恢复、任务故障和含操场的旧演示。陈宇移动样例为5000—15000ms，PAUSED样例采样9000ms。Mock用浏览器localStorage保存数据；刷新演示未结束运行恢复PAUSED，重置按钮清除演示数据。它只用于产品流程验证，不实现A/B的数据库事务、Worker与Redis投递保证。

## 代码分工

| 文件 | 职责 |
| --- | --- |
| `src/api/simulation.ts` | 与冻结HTTP契约对应的DTO和API函数 |
| `src/features/experiments/Experiments.tsx` | 配置编辑、保存、规范化ID及新建运行 |
| `src/features/workbench/RunControls.tsx` | 命令请求、回执轮询、精确事件确认、No-op、重试和停止确认 |
| `src/features/workbench/CampusMap.tsx` / `motion.ts` | 固定地图、角色选择、分段插值与显示时钟 |
| `src/features/workbench/useEventFeed.ts` | 500ms状态、2秒事件补偿、WS提示及重连补齐 |
| `src/mocks/` | 显式开启的本地演示数据与传输替身 |

配置创建、运行创建和控制命令的未确认意图在sessionStorage保留，按操作/运行和模式隔离。对响应不确定的操作，必须复用原ID与原内容重试。已创建运行使用服务端快照；编辑实验不会改写旧运行。

地图仅从自己的RunView读取地点、路线、角色及动作，不以全局模板覆盖旧运行。浏览器用单调时钟记录快照接收锚点；暂停、终态或连接不可用时停止外推，刷新与重连先同步状态、再按连续seq补事件后解锁控制。

## 安装与检查

使用固定版本的React、TypeScript、Vite、Ant Design、TanStack Query和Zustand。依赖锁定在`package-lock.json`，安装使用`npm ci`。

```powershell
npm ci
npm run dev
npm run typecheck
npm run build
npm test
```

开发地址为`http://localhost:5173`。Vite从仓库根目录读取`VITE_*`变量，`VITE_PROXY_TARGET`默认为`http://localhost:8000`；浏览器始终请求相对`/api`路径。后端密钥不能使用`VITE_`前缀。

`src/app`组合Provider；`src/api`定义API传输和健康契约；`src/features/system`保留依赖状态组件；`src/stores`保存界面选择；`src/styles`保存全局样式。业务状态由TanStack Query管理，不写入Zustand。

Docker使用多阶段构建，nginx在80端口提供静态文件，并代理`/api/*`到`api:8000/*`。`/ws/*`转发运行更新提示。`/healthz`仅检查静态服务；`/api/health/ready`检查后端及数据库依赖。W2配置和新建运行的真实服务需A/B装配，未装配时503不代表前端故障。

完整六服务启动方式见仓库根目录README。`npm run preview`用于查看构建产物；API联调使用Vite开发服务或Docker Compose。
