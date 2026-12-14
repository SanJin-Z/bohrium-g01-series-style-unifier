---
name: scientific-series-style-asset-unifier
description: 统一多张科研系列图的配色方案、字体层级、线宽、圆角、箭头样式与标准术语，复用并精确注入可缩放 SVG 图标素材，同时输出可继续复用至新增/替换图稿的 style_config.json 与 asset_mapping.json；支持原生 SVG 系列（可编辑矢量 + PNG 预览）与位图系列双轨交付，严格保持原图方向、节点数与科学内容完整。
---

# 科研绘图｜系列图的素材与风格统一

## 核心原则

1. **视觉统一而不丢失科学内容**：同一系列图稿共享配色表、字体族、字号层级、描边线宽、圆角与箭头标记；每张图原有的节点数、画布方向（横/竖版）、连接关系与科学文本（`terms.csv` 规范替换除外）必须完整保留。
2. **素材精确复用与语义绑定**：按 `assets_map.json` 将指定 SVG 图标以 `<defs><symbol>` + `<use>` 注册并注入对应节点/阶段，匹配风格配色且数量严格达标，不遮挡现有文字。
3. **规则可复用至增量图稿**：生成的 `reusable_style_config.json` 与 `reusable_asset_mapping.json` 可直接通过 `--apply-config` / `--apply-assets` / `--extra-svg` 应用到新增或替换图稿。
4. **交付真实产物与预览**：同时交付可编辑原生 SVG（`image_count=0`、保留真实 `<text>`）、逐张 PNG 预览及总览图 `series_contact_sheet.png`，并通过定量一致性审计。

## 标准执行流程

### 1. 盘点输入与识别轨道

读取 `/input/case.json`、`/input/task.md` 以及输入目录中的所有图稿、`style.json`、`assets_map.json`（若存在）和 `terms.csv`（若存在），运行：

```bash
SKILL_DIR=/skills/weekly-skill
mkdir -p /app/work /app/output
python3 "$SKILL_DIR/scripts/series_unifier.py" inventory --input /input --work /app/work
python3 "$SKILL_DIR/scripts/series_unifier.py" build-spec --work /app/work
```

若挂载路径不同，将 `SKILL_DIR` 替换为本 `SKILL.md` 所在目录。`inventory` 会自动区分系列图与可复用图标素材，并判断走 **轨道 A（SVG 矢量系列）** 或 **轨道 B（位图 PNG/JPG 系列）**。

---

### 轨道 A：SVG 系列图统一与增量复用（优先）

#### 2A. 执行风格、素材与术语统一

```bash
python3 "$SKILL_DIR/scripts/series_unifier.py" unify-svg \
  --work /app/work --out-dir /app/work/unified
```

- 若案例要求**新增或替换图稿并沿用已确认规则**，追加 `--apply-config <已确认style_config.json> --apply-assets <已确认asset_mapping.json> --extra-svg <新增图稿.svg>`。
- 脚本会：
  - 将各图原有填充色按角色稳定映射到 `style.json` 调色板，统一描边、线宽、圆角、`font-family`、字号层级及 `<marker id="arrow-unified">`；
  - 对 `assets_map.json` 指定的素材图标重着色后嵌入 `<defs><symbol>`，并在目标节点非文字遮挡区放置精确数量的 `<use>`；
  - 按 `terms.csv` 执行词边界安全的术语规范替换；
  - 自动调用 `svg_renderer.py`（优先 `cairosvg`/`rsvg-convert`/`inkscape`，回退内建矢量渲染器）输出每张图的高清 PNG 预览及 `series_contact_sheet.png`。

#### 3A. 打开预览图与运行定量审计

打开 `/app/work/unified/series_contact_sheet.png` 及各图 PNG 预览检查视觉效果（配色协调、图标不压字、箭头清晰、无裁切），随后运行：

```bash
python3 "$SKILL_DIR/scripts/series_unifier.py" audit \
  --work /app/work --unified-dir /app/work/unified --out /app/work/consistency_audit.json
```

审计会核验每张图的节点数不变、横竖版方向不变、全系列字体族统一、无遗留散乱颜色、素材数量与 `<use>` 引用完整、无遗留旧术语、`image_count == 0` 且 PNG 预览可读非空白。

---

### 轨道 B：位图（PNG/JPG）系列图统一

若输入系列为栅格图片：

1. 运行 `raster-plan` 生成调色与排版规范：
   ```bash
   python3 "$SKILL_DIR/scripts/series_unifier.py" raster-plan --work /app/work
   ```
2. 逐张调用参考图编辑工具 `generate_image(prompt=..., reference_images=[<当前图>, <参考风格图或指定素材图>], file_path="/app/work/unified/<文件名>", detail="fine")`，在提示词中锁定原图节点数、方向、科学文字与 `style.json` 配色/字体。
3. 运行 `raster-audit` 校验方向、非空白并合成总览图，人工打开 `series_contact_sheet.png` 核验风格一致：
   ```bash
   python3 "$SKILL_DIR/scripts/series_unifier.py" raster-audit \
     --work /app/work --unified-dir /app/work/unified --out /app/work/consistency_audit.json
   ```

---

### 4. 按 `output_contract` 交付并核对 `result.json`

```bash
python3 "$SKILL_DIR/scripts/series_unifier.py" finalize \
  --case /input/case.json --work /app/work --unified-dir /app/work/unified \
  --audit /app/work/consistency_audit.json --output /app/output
```

最后确认 `/app/output/result.json` 包含正确的 `case_id`、`status: "completed"`、全系列 SVG/PNG 文件、可复用的 `style_config.json` 与 `asset_mapping.json`、`consistency_audit.json` 以及 `case.json.output_contract` 声明的全部必填字段。若发生真实阻断，运行 `series_unifier.py fail` 诚实记录原因。
