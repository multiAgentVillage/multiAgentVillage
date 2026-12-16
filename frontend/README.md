# 校园涌现前端

## 校园地图

在完整项目中启动现有后端，再从 `frontend/` 运行下方命令。使用 Node.js 22.12 或更高版本。打开工作台，选择已有格子地图运行，或从「25 人校园小镇预设（town25）」创建运行。在「校园地图」中点击「专注地图」，可按区域定位、搜索角色、跟随移动或查询地点。拖动地图可停止跟随，按 Esc 可收起宽屏或返回工作台。

地图读取 `GET /api/maps/{map_id}` 指定的 Tiled 文件。当前 `campus-grid-v1` 为 60 × 40 格，每格 32 像素。6 个分区、11 个功能区和 26 处地点来自地图清单。分区导航、地点目录和标记仅显示本次运行包含的地点。多人在同一坐标停留时，数字表示该处人数，选中的角色显示在前面。

角色和地点状态来自 `GET /api/runs/{run_id}/state`，事件从 `GET /api/runs/{run_id}/events` 同步。工作台通过 `/ws/runs/{run_id}/updates` 收到更新提示。镜头操作只影响本地视图。前端按后端的移动路径和时间插值，暂停或断开连接时冻结画面。角色数取决于当前运行，`town25` 预设包含 8 名核心角色和 17 名背景角色。

地点详情中的标注容量来自地图清单。停留人数根据运行中已到达该地点的角色统计，允许超过标注容量。地图不限制角色移动，也不会为重叠角色分配额外坐标。

## 开发与验证

使用固定版本的React、TypeScript、Vite、Ant Design、TanStack Query和Zustand。依赖锁定在`package-lock.json`，安装使用`npm ci`。

```powershell
npm ci
npm run dev
npm run typecheck
npm test
npm run build
```

开发地址为`http://localhost:5173`。Vite从仓库根目录读取`VITE_*`变量，`VITE_PROXY_TARGET`默认为`http://localhost:8000`；浏览器始终请求相对`/api`路径。后端密钥不能使用`VITE_`前缀。

`src/app`组合Provider；`src/api`定义API传输和健康契约；`src/features/system`显示实际API及依赖状态；`src/stores`保存界面选择；`src/styles`保存全局样式。业务状态由TanStack Query管理，不写入Zustand。

Docker 使用多阶段构建，nginx 在 80 端口提供静态文件，并将 `/api/*` 和 `/ws/*` 代理到后端。

完整六服务启动方式见仓库根目录README。`npm run preview`用于查看构建产物；API联调使用Vite开发服务或Docker Compose。

## 可选的单文件回放

使用装有项目后端依赖的 Python 环境，在完整仓库的 `frontend/` 目录执行以下命令。常规开发和部署无需执行。

```powershell
python scripts/export-campus-replay.py
node scripts/build-campus-replay.mjs
```

双击打开 `dist/campus.html`。该示例仅在内存中按 `town25` 初始日程调用项目的领域规则和寻路逻辑，生成移动和抵达事件。它不连接运行中的服务、不调用大模型，也不会写入数据库。正式工作台不加载该示例。再次运行 `npm run build` 会清空 `dist/`。
