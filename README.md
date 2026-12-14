# G01｜科研绘图·系列图的素材与风格统一

本 Skill 面向多张科研系列图（流程图、机制图、实验流程组图）的配色、字体、线宽、圆角、箭头统一、SVG 图标素材复用注入与术语规范化，并生成可继续应用到新增/替换图稿的可复用配置文件。

## 目录结构

- `SKILL.md`：Skill 主入口与 SVG / 位图双轨执行流程
- `scripts/series_unifier.py`：输入盘点、规范构建、SVG 风格/素材/术语统一、增量图稿复用、定量审计、位图审计及 `output_contract` 交付闭环
- `scripts/svg_renderer.py`：多后端 SVG→PNG 预览与总览拼图渲染器（支持 `cairosvg`/`rsvg-convert`/`inkscape` 及纯 Python Pillow 矢量回退）
- `selftest/selftest.py`：覆盖 4 类公开样例原型、增量复用、位图轨道及异常拦截的离线回归测试
- `SUBMISSION.md` / `GITHUB_URL.txt`：比赛说明与公开仓库索引

## 依赖

- Python 3 + Pillow（可选 `cairosvg`、`rsvg-convert`、`matplotlib.ft2font`）
- 仅包含 UTF-8 文本文件，可直接挂载至 `/skills/weekly-skill` 运行。
