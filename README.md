# Source Value Chart Skill

一个以数据溯源为先的科研图表生成与编辑 Skill。它将源数据编译为显式图表规范和 `data_map.json`，再由同一映射渲染可编辑 SVG，并从该 SVG 导出 PDF/PNG。适用于柱状图、折线图、散点图、箱线图、热图和多面板组合图。

## 对应评测作品

本仓库对应 Agentic Science Playground `challenge-1bd90d8a`（科研数据图表生成与编辑 Skill）的本次提交作品。入口是根目录的 [`SKILL.md`](SKILL.md) 与 [`run.py`](run.py)；完整模块位于 [`lib/`](lib/)，规范位于 [`schema/`](schema/)。[`GITHUB_URL.txt`](GITHUB_URL.txt) 第一行指向本公开仓库。

本地测试使用 [`examples/`](examples/) 中明确标记的合成数据，不包含正式评测案例或其答案。

## 调用

```sh
python3 run.py --case /input/case.json --out /app/output
```

自动推断仅是草稿。需要科学判断时，修改第一次运行产生的未编译 `chart_spec.json`，再用 `--spec` 明确确认；不要手改已编译数值或重复添加变换：

```sh
python3 run.py --case /input/case.json --out /app/output --spec /app/work/chart_spec.json
```

规范字段见 `schema/chart_spec.schema.json`，最小合成示例见 `examples/`。示例数值不是科研观测或正式案例答案。

## 输入与运行依赖

支持 case JSON 内嵌表格，以及运行时提供的 CSV、TSV、JSON、XLSX、TXT/MD 表格和 SVG。JSON 可为显式表对象、无歧义的扁平记录数组或表对象数组；解析先看实际 `columns`/`rows` 或 `data` 结构，再识别 case envelope，因此名为 `figure` 的合法数据表不会被排除，真正的图表配置也不会被误读为数据行。XLSX 优先使用 openpyxl，不可用时使用内置 ZIP/XML 只读解析器。公式只读取文件中已有的缓存值，不执行公式。

核心解析和 SVG 生成使用 Python 标准库。可选依赖与外部工具按实际环境探测：openpyxl、fontTools、CairoSVG、PyMuPDF，以及 fontconfig、rsvg-convert、pdftoppm、pdfinfo、pdftotext、pdffonts。未安装的 capability 会在 `probe.json` 和相应报告中注明；运行时不联网安装依赖。

PDF 中的科学数据须先由运行环境中的 PDF 工具真实提取，再转录为带来源定位的规范；不能从位图、几何位置或文件名估数。字体不随包捆绑，只选择本机实际存在且覆盖所需 CJK 字形的字体，并记录替换。默认样式和 RGB 色值位于 `templates/style.json`，可直接配置。

## 输出

| 文件 | 用途 |
|---|---|
| `result.json` | 状态、全部 `output_contract` 根字段、真实产物登记、证据、不确定性、修改记录和布局建议 |
| `figure.svg` | 分层、带稳定元素 ID 和真实文本的可编辑矢量源文件 |
| `figure.pdf` / `figure.png` | 从同一 SVG 导出的投稿/检查版本 |
| `chart_spec.json` | 供 Agent 审核、修改和重新编译的未变换规范 |
| `chart_spec.compiled.json` | 实际渲染规范、完整变换链及 `input_spec` 原始规范快照；复跑验证派生结果且不重复变换 |
| `data_map.json` | 图元与表/列/行/原值的双向映射，包含全部显示数值和辅助图元 |
| `annotation_check.json` | 单位与轴、量级、图例、误差线、显著性、样本量六项检查 |
| `source_manifest.json` / `evidence.json` | 来源版本、哈希和逐项证据定位 |
| `render_audit.json` | 写盘后 XML 重解析、图元覆盖、请求/有效画布、面板边界、文字测量，以及分开的 `layout_advisories` 与 `layout_action_required` |
| `export_report.json` / `verification.json` | 实际后端、PDF 文本/页面/字体证据、PNG 解码检查和验证结论 |
| `run_metadata.json` / `reproduce.sh` | 输入与输出哈希、导出参数、布局状态及复跑命令 |

`result.json` 中的文件字段统一来自当前输出目录的真实产物登记表；只有存在且非空的文件才会登记。合同支持对象、字段数组及 `properties`/`fields` 形式，并按声明的字符串、数组、对象等类型返回值。缺失或未知字段不会被编造。

## 数据和统计边界

- 所有统计变换、仿射变换、误差计算、箱线统计和数字格式化均在 `data_map` 前或生成该映射时完成；渲染器不访问原始表格。
- 配对误差列（如 `A_SD`、`SD_A`、`A_standard_deviation`、`A_95% CI`）归属于对应测量列，不再作为独立测量系列。通用误差列只有显式指定时才由多系列共享，并记录 `explicit_shared`；隐式共享有歧义时不分配误差，保留可审查草稿。
- SD/SEM/CI 含义按系列保存。聚合仅支持显式 mean/median 和可选 SD/SEM；箱线图使用 Tukey 1.5×IQR 须线及线性 R type 7 分位数。即使输入标记为 compiled，也会从操作数独立重算中心、误差、样本量、须线和离群值，拒绝篡改。
- 分组身份由 `series_column`、`series_raw` 和 `value_column` 构成，显示名称不是科学身份；原值按类型比较，`"01"` 与 `1` 不会合并。派生摘要的全部操作数必须共享同一 x/类别身份，汇总行坐标也必须与之匹配。新聚合/箱线摘要不继承重复测量的误差或显著性标记。
- 缺失值和非有限值不会被替换为零；无效行会省略并报告。`n` 必须是严格正的有符号 64 位整数，不接受布尔值、超范围指数或小数截断；`"3.0"`、`"3e0"` 等精确整数字符串可解析，`"3.5"` 仍被拒绝。不自动选择显著性检验，不生成 p 值，不猜测星号含义或单位。
- `error_type=NONE` 禁止误差图元并停止自动误差列推断。直接提供的原始行若已链接误差单元格，会将其转入 `suppressed_error` 证据而不绘制；派生摘要仍须通过所声明统计量的独立重算。
- 审核后的最小来源可以省略 `x_raw`、`error_raw`、`n_raw` 等冗余链接快照，编译器会从精确的表/行/列补全并继续校验规范化值；显式提供的不一致快照仍会阻断。分组身份所需的 `series_raw` 不在自动补全范围内。
- `x_unit`/`y_unit` 可单独给出。仿射规范支持 `scale`、`offset` 及可选 `input_unit`/`output_unit`；声明显示单位必须与源和变换一致。

## 自适应布局

`style.canvas.auto_fit` 默认为 `true`，声明的画布尺寸是最小值。fontTools 可用时按实际字体水平量度测量文本，不可用时采用保守的 Unicode 宽度估算；图例、刻度、轴标题、图注、显著性和热图色阶共同参与布局。多面板同行对齐，必要时扩展画布而不修改科学数值。

```json
{
  "style": {
    "canvas": {"auto_fit": true, "panel_width": 760, "panel_height": 520},
    "export": {"png_dpi": 300, "background": "#FFFFFF", "color_space": "RGB"}
  }
}
```

设置 `auto_fit=false` 时保持声明尺寸，优先换行、旋转、刻度抽稀和适度缩小绘图区，不会仅因文本过长抛出异常。热图单元格及整幅绘图区的自动扩宽均设有上限，长显著性文本在单元格内完整换行或缩小，避免极端宽高比；确实无法容纳的强制标注仍报告溢出。标注候选位置同时避让文字、柱体、点、误差线、折线连线、箱线图元、坐标刻度及其他面板。

默认启用的可选数值标签只有在无安全候选位置时才可省略，且必须保留在 `data-value`、`title` 和 `data_map.json`；这类成功降级记录为 advisory。用户显式设置 `show_values=true` 时，无法显示所要求标签属于 `layout_action_required`。强制显著性标注不会被静默删除。只有未解决事项进入 `missing_information` 并阻止完成；`layout_status`、`data_mapping_status` 和科学来源校验仍分别报告。

## SVG 编辑边界

SVG 编辑按元素 ID 执行显式 `set_text`/`set_attribute`，保留未指定元素并保存 `source_original.svg`。数值修改须带表/列/行来源，`edit.annotation_review` 必须为六项检查分别给出 `pass` 和证据。未改动的完整数字文本可按原文件哈希和元素 ID 登记来源；混合文本/样式操作读取最终实际文本，不会把字号或位置误记为科学数值。

`set_attribute` 仅允许按元素类型授权的呈现属性及文本/tspan 位置。数据几何、元素 ID、viewBox、链接、来源/data 属性、外部 URL 和未知属性会被阻断；不存在用于修改科学图元几何的隐式操作。原有嵌入位图数量必须保持不变。写盘后的 SVG 会再次独立解析并审核。

## 导出降级与证据限度

SVG 是唯一图形来源。PDF/PNG 导出依次尝试 CairoSVG、rsvg-convert、PyMuPDF；PyMuPDF 或 pdftoppm 也可将生成的 PDF 渲染为 PNG。所有实际采用或失败的后端均写入 `export_report.json`。PDF 必须能被解析，PNG 必须有效且经解码像素检查非空白。

PDF 文本、页面边界和字体检查尽可能覆盖所有页面；工具不可用或输出不可解析时标记 `not_verified`。这些记录证明导出结构和可读性证据，不替代科学内容判断。只生成 SVG 不代表完整完成。

## 完成前终审

打开实际 PNG，并检查同一 SVG 导出的 PDF 渲染页；核对裁切、重叠、图例与系列、误差线、显著性、样本量和异常宽高比。随后用 `source_to_marks` 从代表性源单元格追踪到可见图元，再用 `mark_to_source` 从显示图元反向追踪来源，覆盖派生值、误差和离群点。JSON 中的 `pass` 不能替代上述图面与双向映射检查。

## 包自检

```sh
python3 check_pack.py /path/to/source-value-chart-skill
```

包只包含 UTF-8/LF 文本资源，不依赖个人绝对路径、网络访问、预制答案或运行时安装。
