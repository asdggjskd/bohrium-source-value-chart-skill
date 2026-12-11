# Source Value Chart Skill

一个以数据溯源为先的科研图表生成与编辑 Skill。它将源数据编译为显式图表规范和 `data_map.json`，再由同一映射渲染可编辑 SVG，并从该 SVG 导出 PDF/PNG。适用于柱状图、折线图、散点图、箱线图、热图和多面板组合图。

## 对应评测作品

本仓库对应 Agentic Science Playground `challenge-1bd90d8a`（科研数据图表生成与编辑 Skill）的本次提交作品。作品入口是根目录的 [`SKILL.md`](SKILL.md) 与 [`run.py`](run.py)；完整模块位于 [`lib/`](lib/)，规范位于 [`schema/`](schema/)。[`GITHUB_URL.txt`](GITHUB_URL.txt) 第一行指向本公开仓库。

本地测试使用 [`examples/`](examples/) 中明确标记的合成数据，不包含正式评测案例或其答案。

## 调用

```sh
python3 run.py --case /input/case.json --out /app/output
```

自动推断仅是草稿。需要人工或 Agent 判断时，修改第一次运行产生的未编译 `chart_spec.json`；不要手改已编译文件中的数值或重复添加变换：

```sh
python3 run.py --case /input/case.json --out /app/output --spec /app/work/chart_spec.json
```

规范字段见 `schema/chart_spec.schema.json`，合成示例见 `examples/`（不是正式案例答案）。

## 运行依赖与安装

在具备所需工具的 Python 3 运行环境中，将本目录复制到可访问路径后直接调用 `python3 /path/to/this-directory/run.py`；无需联网安装，也没有全局注册、私有路径或安装脚本依赖。不可开写的 Skill 目录仍可读取并执行，输出目录须单独可写。

Python 标准库承担 XML/SVG、JSON、CSV/TSV 和备用 XLSX 读取。开放环境可利用 `openpyxl` 读取 XLSX、`CairoSVG`、`rsvg-convert` 或 `PyMuPDF` 导出 PDF/PNG，并以 `fontTools` 和系统字体检查字形覆盖。运行不会静默安装缺失依赖；实际探测结果写入 `probe.json`。本包不固定第三方包版本，实际 Python、运行平台和所采用导出后端分别由探测与执行记录确认，不将未验证的库版本或可用性写入作品说明。

字体来自运行环境实际发现的字体文件，不随本作品内嵌或联网下载。本仓库提供的 `templates/style.json` 是默认样式资源，不代表某特定期刊的官方模板。目标期刊尺寸、字号、色彩及其他要求应通过显式样式规范传入，再按实际 `render_audit.json` 和 `export_report.json` 检查。

不适用于从 PNG/JPEG 等位图或 SVG 内嵌位图反推精确科学数值。此类任务需要真实源表或可定位的原文证据，不能由像素、文件名、字号或展示属性替代。

## 输入

支持 case JSON 内嵌表格，以及运行时提供的 CSV、TSV、JSON、XLSX、TXT/MD 表格和 SVG。XLSX 优先使用 openpyxl；不可用时使用内置 ZIP/XML 只读解析器。公式只读取文件中已有的缓存值，不执行公式。PDF 中的科学数据须先由运行环境中的 PDF 工具真实提取，再转录为带来源定位的规范；不能从位图估数。

## 输出

| 文件 | 用途 |
|---|---|
| `result.json` | 状态、全部 `output_contract` 根字段、产物、证据、不确定性和修改记录 |
| `figure.svg` | 分层、带稳定元素 ID 和真实文本的可编辑矢量源文件 |
| `figure.pdf` / `figure.png` | 从同一 SVG 导出的投稿/检查版本 |
| `chart_spec.json` | 供 Agent 审核、修改和重新编译的未变换规范 |
| `chart_spec.compiled.json` | 本次实际渲染的规范与变换链，内嵌不可变 `input_spec` 原始规范快照；复跑读取此文件且不重复变换 |
| `data_map.json` | 图元与表/列/行/原值的双向映射，包含全部显示数值 |
| `annotation_check.json` | 单位与轴、量级、图例、误差线、显著性、样本量六项 pass/fail |
| `source_manifest.json` / `evidence.json` | 来源版本、哈希和逐项证据定位 |
| `render_audit.json` / `verification.json` | 图元覆盖、导出有效性、字体及源一致性检查 |
| `probe.json` | 当前运行环境实际可用的库、命令和字体 |
| `reproduce.sh` | 使用相同 case 和已编译规范复跑，不重复执行变换 |

## 方法和边界

- 所有统计变换、单位变换、误差计算、箱线统计和数字格式化均在生成 `data_map` 前或生成该映射时完成；渲染器不访问原始表格。
- 不自动选择显著性检验，不猜测 SD/SEM/CI，不生成 p 值。误差含义、显著性含义及样本量没有来源时，相应检查失败或明确标记缺失。
- 缺失值不会被替换为零。默认推断不执行聚合、排序、插值或单位换算；这些操作必须在规范中显式声明。
- 字体回退只选择本机实际存在且覆盖所需字形的字体，不把未经核验的机器翻译当作等价替代。缺少 CJK 字形覆盖时会阻断并记录原因，避免输出方框。
- SVG 编辑按唯一元素 ID 执行显式 `set_text`/`set_attribute` 操作，保留未指定元素并保存 `source_original.svg`；数值修改须带表/列/行/原值，`edit.annotation_review` 必须为六项检查分别给出结果和证据。不支持通过像素位置反推精确数值。
- `set_text` 仅接受不含渲染子节点及非空白子节点尾随文本的 `<text>` 或叶级 `<tspan>`，避免覆盖相邻文本。对于解释性 `<title>`、`<desc>` 和 `<metadata>` 子树：保留节点及必要尾随空白，不把说明文字混入科学数值、可见文本或字体检查；其子节点后的渲染尾随文本仍受完整性与来源校验。
- 未改变的完整数值文本按原 SVG 哈希与真实元素 ID 溯源，完整父文本锚点优先，不为同一数值重复登记父子图元；没有父级锚点时，可分别追溯具有稳定 ID 的数值 `<tspan>` 叶节点。带来源的数值文本修改必须使完整父文本最终等于该数值，不支持把此类数值插入复合非数值标题，也不支持只修改数字片段却保留来源不明的整体数值。仅改变样式的数值叶节点可保留其未改动父文本的来源；若清空其他文字后意外组成新的整体数值，原有片段锚点或样式操作不能替代对完整数值的有源修改。
- 文本与样式混合修改从最终实际目标文字取得显示值，使用最后一次文本修改的来源；纯样式修改不改变原数值的来源锚定，颜色或字号不写入科学数值。全部修改仍保存在带 old/new、操作原因和来源的修改日志中，样式修改同时标注为仅展示属性操作。

## 导出降级

SVG 是唯一图形来源。PDF/PNG 导出依次尝试 CairoSVG、rsvg-convert、PyMuPDF；PyMuPDF 也可将生成的 PDF 渲染为 PNG。所有实际采用或失败的后端均写入验证记录。只生成 SVG 不代表完整完成。

## 包自检

```sh
python3 check_pack.py /path/to/source-value-chart-skill
```

包只包含 UTF-8/LF 文本资源，不依赖个人绝对路径、网络访问、预制答案或运行时安装。
