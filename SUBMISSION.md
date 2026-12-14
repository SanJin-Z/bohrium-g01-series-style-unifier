# G01｜科研绘图·系列图的素材与风格统一

## 好任务

本 Skill 面向科研论文与汇报中的多张系列插图（实验流程图、研究路线图、机制示意组图等）的风格统一、图标素材复用与跨图术语规范化任务。典型输入包括一组系列图稿（原生 SVG 或位图）、`style.json` 风格配置、可选的 `assets_map.json` 与可复用 SVG 图标素材（如 `sample_tube.svg`、`incubator.svg`、`plate_reader.svg`）、可选的 `terms.csv` 术语对照表以及 `case.json`；期望产出为视觉统一后的全部系列图稿（保留可编辑 SVG 与验证可读的 PNG 预览）、可继续复用到新增或替换图稿的 `style_config.json` 与 `asset_mapping.json`、定量一致性审计报告 `consistency_audit.json` 及满足 `output_contract` 的 `result.json`。

该任务的核心难点在于：
1. 不同图稿往往由不同工具或作者绘制，存在填充色杂乱、描边粗细不一、字体不统一、箭头风格各异的问题；
2. 强行统一风格或调用生图模型重绘时，极易改变原图横竖版方向、丢失节点或引入文字遮挡；
3. 新增或替换图稿时，需要一份真正可落地的结构化规则与素材映射，而不是一次性的口头建议。

本 Skill 不负责自行创造未提供的科学内容或修改原图研究结论，不将单一顶刊风格当作唯一标准，也不通过删除节点或缩短科学内容来换取版面整齐。

## 好作品

- `SKILL.md` 规定了 SVG 矢量与位图（PNG/JPG）双轨统一流程：输入盘点与分类 → 规范抽取与配置文件生成 → 风格/素材/术语统一或增量复用 → 拼图预览目视检查 → 定量审计 → 契约交付。
- `scripts/series_unifier.py` 提供 8 个子命令：`inventory` 递归扫描并自动区分系列图与可复用图标素材，记录节点数、方向、配色、字体等基线；`build-spec` 兼容多种 `style.json` / `assets_map.json` / `terms.csv` 字段格式，生成可复用的 `reusable_style_config.json` 与 `reusable_asset_mapping.json`；`unify-svg` 按角色把多套旧配色稳定映射到 `style.json` 浅色表面与主色调（并自动保障深色底文字反白对比度、术语替换后超宽文本自动缩字或 `<tspan>` 换行、统一 `<marker id="arrow-unified">` 箭头、以 `<defs><symbol>` + `<use>` 注入精确数量的图标素材且避免压字），同时支持 `--apply-config` / `--apply-assets` / `--extra-svg` 直接复用至新增或替换图稿；`audit` 定量校验节点数、方向、全系列字体、调色板合规、素材引用计数、零遗留旧术语、`image_count == 0` 及 PNG 预览非空白与方向匹配；`raster-plan` / `raster-audit` 覆盖位图系列；`finalize` 与 `fail` 完成自适应 `output_contract` 交付与诚实失败退出。
- `scripts/svg_renderer.py` 优先调用 `cairosvg`、`rsvg-convert`、`inkscape`，在缺少外部光栅化工具时自动回退到纯 Python Pillow 矢量渲染器（支持 `viewBox`、变换矩阵、`<symbol>`+`<use>`、`<marker>`、圆角矩形、多段 `<path>` 与多行 `<tspan>`），并合成 `series_contact_sheet.png` 供视觉核对。
- `selftest/selftest.py` 在临时目录构建合成夹具，验证 4 类公开样例原型、增量图稿复用、位图轨道及异常拦截，不向提交包写入图像或缓存。

## 好效果

本机使用 `python3 -B -m py_compile` 完成全部 Python 脚本语法检查，并运行 `selftest/selftest.py` 通过 5/5 组离线回归，并实际打开生成的 `series_contact_sheet.png` 检查视觉效果：
- **01-01 跨图风格统一**：将横版 3 节点图与竖版 2 节点图统一到同一调色板、圆角、线宽与字体族，保留各自横/竖版方向与全部节点（`all_pass=true`、`cross_figure_font_unified=true`）。
- **01-02 多图与增量复用**：在统一 3 张系列图后，直接用导出的 `reusable_style_config.json` 处理第 4 张不同字体的新增图稿 `series_d_new.svg`，4 图跨图字体与配色全部一致。
- **01-03 素材识别与精确注入**：准确将 `sample_tube.svg`、`incubator.svg`、`plate_reader.svg` 识别为可复用素材（未将 `figure: series_a.svg` 误判为素材），重着色并嵌入 `<symbol>`，在目标节点右上角注入精确数量（2 / 1 / 1）的 `<use>` 图标且无压字。
- **01-04 跨图术语规范化**：按 `terms.csv` 边界安全替换 `RNAseq` → `RNA-seq`、`DEG` → `Differentially Expressed Genes`，对变长后的节点标签自动缩字适配边框，无溢出且无旧术语残留。
- **Track B 与异常拦截**：验证位图系列 `raster-plan` / `raster-audit` 流程、删减节点触发 `audit` 失败阻断，以及 `fail` 子命令诚实退出。

上述验证基于合成测试夹具（公开材料仅提供 4 组 `input_manifest.json` 索引而未包含原始 SVG/PNG 文件），未在本地真实运行外部生图模型，也不等同于官方隐藏测试集与 DeepSeek Harness 实跑结果。
