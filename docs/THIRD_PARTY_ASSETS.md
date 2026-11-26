# 第三方代码与美术素材来源清单

依据 [project-plan-v2.md](project-plan-v2.md) 第 3.10 节与当前工程红线：**代码仓库的开源许可证不能自动覆盖第三方美术素材。** 所有引入本项目仓库的外部地图瓦片、角色精灵图、图标与字体均须在本文件登记来源、版本与许可证。

> **明确禁令**：斯坦福 `joonspk-research/generative_agents` 仓库中的像素地图与角色 PNG（CuteRPG / LimeZu / Pipoya）受原作者独立授权限制，**禁止直接复制进本项目的公开仓库或最终交付包**。请使用 CC0 / MIT / CC-BY-SA 等合规素材替代，或按正版授权规范独立处理。

## 当前已登记素材

| 资产路径 | 类别 | 来源与作者 | 版本 / 获取日期 | 许可证 | 署名与分发要求 |
| --- | --- | --- | --- | --- | --- |
| *(待 Stage 1/2 引入静态 Tiled 地图与精灵图后登记)* | — | — | — | — | — |

## 推荐合规素材源（供 Stage 1–2 选用）

- **Kenney.nl**（`https://kenney.nl/assets`）：CC0 1.0 Public Domain，可免费商用与公开分发，适合校园瓦片与建筑地图。
- **Universal LPC Spritesheet Generator**（`https://liberatedpixelcup.github.io/Universal-LPC-Spritesheet-Character-Generator/`）：CC-BY-SA 3.0 / GPL 3.0，支持快速生成 25 个带四向行走动画帧的不同角色精灵图（须保留自动生成的 `credits.csv` 署名清单）。
- **Tiled Map Editor**（`https://www.mapeditor.org/`）：开源标准地图编辑器，导出 JSON 格式可直接被 Phaser 3 与后端解析。
