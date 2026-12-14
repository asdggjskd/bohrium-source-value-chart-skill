---
name: source-value-chart
description: Create or edit source-bound scientific charts from supplied tables, papers, or editable SVG. Use for bar, line, scatter, box, heatmap, and multi-panel figures requiring traceable values, editable vectors, annotation checks, and rendered exports.
---

# Source-bound scientific charts

## Workflow
1. Read `/input/case.json`, `/input/task.md`, and every actual supplied material. Treat the task and its `output_contract` as authoritative; never infer scientific values from filenames or domain labels.
2. Run `python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output` from any working directory. Work files may go under `/app/work`.
3. Inspect `probe.json`, sources, editable `chart_spec.json`, actual-render `chart_spec.compiled.json`, `data_map.json`, and `missing_information` in `result.json`. The first run writes a valid partial result early.
4. Compare the uncompiled specification with requested chart type, source rows, units, grouping, panels, style, and edit instructions. Automatic inference is only a draft; never apply a recorded transform twice during reproduction. Check that paired error columns belong to the intended measurements; one generic error column cannot be shared silently by multiple measurements. For grouped panels, verify the source `series_column`/`series_raw` and exact series-name correspondence. Inspect the actual preview for complete labels, spacing, and overlap, not only the ID audit.
5. If any interpretation needs scientific judgement, edit a copy of `chart_spec.json` under `/app/work`, using `schema/chart_spec.schema.json`; then run with `--spec /app/work/chart_spec.json`. Add only exact values transcribed from supplied sources, each with table/column/row locators. For PDF sources, use actual extracted tables or text; never estimate values from pixels.
6. For an existing editable SVG, apply explicit `edit.set_text`/`set_attribute` operations by unique element ID, preserve unrelated content, and supply evidence-backed `annotation_review` for all six checks. `set_text` accepts `text` or leaf `tspan` only without rendered children or non-whitespace child-tail text. Preserve `title`, `desc`, and `metadata` subtrees, but exclude their contents from rendered numeric analysis and font collection. Unchanged numeric text maps to source SHA256 and its actual stable ID; changed numeric text requires table/column/row/raw_value. Prefer one unambiguous complete-parent or numeric-leaf anchor, never duplicate parent/child marks, and block composite numbers left without a complete source anchor. A sourced numeric edit must resolve to that numeric value as the complete rendered parent text; never insert it into a compound non-numeric label or rely on an unchanged sibling fragment or a style operation to authorize a newly composed number. For mixed text/style operations, derive the displayed value from the actual final target text, not a color, font-size, or other style value. Never infer scientific values from pixels.
7. Re-run after corrections. Confirm `figure.svg` has real `<text>` and grouped marks, and that `figure.pdf` and `figure.png` are genuine exports from that same SVG.
8. Inspect `annotation_check.json` and `render_audit.json`. All six checks must be `pass`, with explicit not-applicable reasons where relevant. A successful parse alone never justifies `case_status=complete`.
9. Before finishing, verify that `result.json` contains `case_id` and every original `output_contract` key at the root, with the required value types. Correct unresolved fields or leave explicit `missing_information`; never blank or invent them.

## Data and annotation invariants
- The renderer reads numeric positions and displayed numeric labels only from `data_map.json`; do not insert values directly into SVG code.
- Every bar, point, heatmap cell, box statistic, error bar, line vertex, significance mark, and displayed data value needs stable IDs and source operands.
- Keep raw values, normalized values, source file hashes, transformations, number formats, and bidirectional source/mark indexes. A declared grouped panel requires every plotted operand to retain its group-column binding; swapping series names must fail. Verify mean/median, sample size, SD/SEM, and affine chains from the actual operands rather than trusting edited derived values.
- Separate same-category boxplots by series. Preserve complete legend names when adapting columns or wrapping, retain inter-word spaces, and keep right-edge numeric labels inside the plotting area. If the declared canvas cannot fit them, report the layout limit instead of clipping scientific text.
- Never guess SD/SEM/CI, p-values, star meanings, units, or summary sample size. Derive `n` only from explicit fields or requested replicate aggregation.
- Check Chinese glyph coverage before rendering. Use an installed CJK font and record substitution in `result.json`; if coverage is unavailable, block rather than emit tofu boxes or unverified translations.

## Failure modes
| Condition | Required action |
|---|---|
| required case field or usable data missing | write `case_status=blocked` and precise `missing_information`; do not draw a placeholder |
| ambiguous source or chart request | save a partial result, revise the specification from evidence, or report the ambiguity |
| error ownership ambiguous or declared group binding missing | block until unique measurement/group sources are supplied; never copy an error or group silently |
| scientific labels cannot fit the declared canvas | increase panel dimensions or disable optional data labels; do not clip or truncate the values or names |
| PDF/editor/converter unavailable | use a listed fallback; retain valid artifacts and record any unverified export check |
| annotation or render audit fails | set `case_status=incomplete`, preserve useful artifacts, and state the failed check |
| budget nearly exhausted | keep the valid partial result and existing real artifacts; stop improving |

## Final checks
- `data_map` IDs equal the data-bearing SVG IDs; source-to-mark and mark-to-source lookups agree.
- Axis labels/units, scale, legend order, error meaning, significance, and sample size match the sources and task.
- Preview is non-blank and opens; editability, export dimensions, fonts, sources, and change records are verified.
