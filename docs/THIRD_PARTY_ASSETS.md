# 第三方代码与美术素材来源清单

依据 [project-plan-v2.md](project-plan-v2.md) 第 3.10 节与当前工程红线：**代码仓库的开源许可证不能自动覆盖第三方美术素材。** 所有引入本项目仓库的外部地图瓦片、角色精灵图、图标与字体均须在本文件登记来源、版本与许可证。

> **明确禁令**：斯坦福 `joonspk-research/generative_agents` 仓库中的像素地图与角色 PNG（CuteRPG / LimeZu / Pipoya）受原作者独立授权限制，**禁止直接复制进本项目的公开仓库或最终交付包**。请使用 CC0 / MIT / CC-BY-SA 等合规素材替代，或按正版授权规范独立处理。

## 当前已登记素材

| 资产路径 | 类别 | 来源与作者 | 版本 / 获取日期 | 许可证 | 署名与分发要求 |
| --- | --- | --- | --- | --- | --- |
| `backend/app/assets/maps/campus-grid-v1/manifest.json` | 静态格子地图 Manifest（60×40） | 本项目原创自建（`backend/scripts/generate_campus_grid_v1.py`） | v1 / 2026-11-27 | 项目原生开源（无第三方版权依赖） | 无外部署名要求 |
| `frontend/public/maps/campus-grid-v1/tiled.json` | Tiled 1.10 JSON 地图骨架（60×40） | 本项目原创自建（`backend/scripts/generate_campus_grid_v1.py`） | v1 / 2026-11-27 | 项目原生开源（无第三方版权依赖） | 无外部署名要求；配套瓦片图集与角色精灵表已登记于下两行 |
| `frontend/public/maps/campus-grid-v1/tileset.png` | 校园格子地图瓦片图集（256×32，8×32px 瓦片） | 本项目原创自建（`frontend/scripts/generate-pixel-assets.mjs`） | v1 / 2026-11-28 | 项目原生开源（无第三方版权依赖） | 无外部署名要求；后期替换为 Kenney 等第三方素材时须更新本表 |
| `frontend/public/sprites/{default,student-1..student-25}.png` | 角色四向行走像素精灵表（96×128，3×4 帧，32×32px） | 本项目原创自建（`frontend/scripts/generate-pixel-assets.mjs`） | v1（8 套）/ 2026-11-28；v2（Stage 4 扩充至 25 套）/ 2026-12-13 | 项目原生开源（无第三方版权依赖） | 无外部署名要求；后期替换为 LPC / 自定义精灵表时须同步更新本表与 `asset-registry.ts` |
| `backend/app/assets/maps/tsinghua-grid-v1/manifest.json` | 浓缩版清华园静态格子地图 Manifest（84×56，8 分区 / 22 区域 / 54 语义地点 / 259 slots） | 本项目原创自建（`backend/scripts/generate_tsinghua_grid_v1.py`） | v1 / 2026-12-18 | 项目原生开源（无第三方版权依赖） | 无外部署名要求；仅包含几何/碰撞/语义地点与只读 `info_text` |
| `frontend/public/maps/tsinghua-grid-v1/{tiled.json,tileset.png}` | 浓缩版清华园开源默认皮肤 Tiled 1.10 地图（84×56）与 30 瓦片图集（含原创木椅、礼堂软座与长椅） | 本项目原创自建（`backend/scripts/generate_tsinghua_grid_v1.py`） | v1 / 2026-12-18 | 项目原生开源（无第三方版权依赖） | 无外部署名要求；在无外置商业皮肤包或 `?skin=default` 时自动启用 |
| `frontend/public/maps/tsinghua-grid-v1/landmarks/{second-gate-base,second-gate-lintel,auditorium-dome,lotus-pavilion-base,lotus-pavilion-roof}.png` | 清华园特色地标 2.5D 像素贴图（二校门、大礼堂红砖穹顶、荷塘八角亭，含穿门/入亭遮挡分层） | 项目定制原创 AI 像素地标（纯文字风格提示生成，经 `scripts/process_landmark_sprites.py` 去背像素化与尺寸校准；严禁喂入任何第三方受版权保护素材原图） | v1 / 2026-12-18 | 项目自有素材（开源仓库可分发） | 保留脚本来源说明；不含第三方商业像素包切片 |

## 外置商业正版皮肤包（严格 `.gitignore`，严禁提交至公开仓库）

| 本地路径（仅限本地/授权演示部署） | 类别 | 来源与作者 | 授权与合规边界 |
| --- | --- | --- | --- |
| `assets_external/hana_caraka/`（原始包）→ `frontend/public/skins/hana/`（`python scripts/build_hana_skin.py --full` 编译产物） | 可选增强皮肤包：Hana Caraka Topdown Tileset / Fantasy Interior / Base Character（编译为 `tsinghua-grid-v1` 底图/前景/8 帧水波/4 帧瀑布与 26 套 8×4 `40×40` 角色精灵） | Otterisk · [Topdown Tileset](https://otterisk.itch.io/hana-caraka-topdown-tileset) / [Fantasy Interior](https://otterisk.itch.io/hana-caraka-fantasy-interior) / [Base Character](https://otterisk.itch.io/hana-caraka-base-character)（项目皮肤编译版本 v5，初次登记于 2026-12-18。原包版本、取得日期与购买凭证以持有人的 itch.io 订单为准） | 官方允许在项目内使用与修改，禁止单独转售、重新打包或再分发素材及修改版，禁止用于游戏制作工具或代码模板。**严禁提交至公开 GitHub 仓库或公开发行包**（已通过 `.gitignore` 强制屏蔽）；**严禁将作者原图或派生图用于 AI 模型训练**；仅限持有授权者在本地开发或受控演示服务器通过构建脚本编译使用。缺少该目录时前端自动零 404 回退至上述 100% 开源默认皮肤。 |

Stage 6.1 的 v4 构建复用已登记的 Hana 家具和人物，在构建阶段按床垫、坐垫的有效区域定位，局部镜像、着色或最近邻缩放。室外双人木长椅由项目脚本原创绘制。公开仓库只保存定位参数和生成代码，原始包、编译产物与浏览器画面均留在本地。没有新增第三方来源。

## 推荐合规素材源（供后续美术风格调教替换参考）

- **Kenney.nl**（`https://kenney.nl/assets`）：CC0 1.0 Public Domain，可免费商用与公开分发，适合校园瓦片与建筑地图。
- **Universal LPC Spritesheet Generator**（`https://liberatedpixelcup.github.io/Universal-LPC-Spritesheet-Character-Generator/`）：CC-BY-SA 3.0 / GPL 3.0，支持快速生成 25 个带四向行走动画帧的不同角色精灵图（须保留自动生成的 `credits.csv` 署名清单）。
- **Tiled Map Editor**（`https://www.mapeditor.org/`）：开源标准地图编辑器，导出 JSON 格式可直接被 Phaser 3 与后端解析。

### Stage 7.1 Hana v5

沿用上述 Otterisk 授权与隔离规则。在本地通过同一 --full 入口生成原生待机、家具姿态、环境动画、照明遮罩与锚点。原图、派生图、截图与包含资源的构建包均不得提交或公开分发。未增加购买来源。

验收返工继续使用 [Hana Caraka](https://otterisk.itch.io/hana-caraka-topdown-tileset) 的本地授权包。配置插图由已使用的校园地图合成，灯光遮罩按建筑几何生成。新绘的路灯与嫩芽指示符不依赖其他素材包。验收对照页只引用本地忽略目录的图片。

### Stage 7.1 中文像素字体

- [Fusion Pixel Font](https://github.com/TakWolf/fusion-pixel-font)，TakWolf，简体中文 10 点阵比例字形。前端锁定 @fontsource/fusion-pixel-10px-proportional-sc 5.3.1，通过本地构建分发原版 WOFF2 / WOFF，无运行时第三方字体请求。
- 字体使用 SIL Open Font License 1.1。保留字体名及完整[许可证与上游声明](../frontend/public/Fusion-Pixel-LICENSE.txt)，随 public 一并构建。其他点阵仅供本地试排，未引入发布包。
