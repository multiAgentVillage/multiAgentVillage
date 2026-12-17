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

## 推荐合规素材源（供后续美术风格调教替换参考）

- **Kenney.nl**（`https://kenney.nl/assets`）：CC0 1.0 Public Domain，可免费商用与公开分发，适合校园瓦片与建筑地图。
- **Universal LPC Spritesheet Generator**（`https://liberatedpixelcup.github.io/Universal-LPC-Spritesheet-Character-Generator/`）：CC-BY-SA 3.0 / GPL 3.0，支持快速生成 25 个带四向行走动画帧的不同角色精灵图（须保留自动生成的 `credits.csv` 署名清单）。
- **Tiled Map Editor**（`https://www.mapeditor.org/`）：开源标准地图编辑器，导出 JSON 格式可直接被 Phaser 3 与后端解析。
