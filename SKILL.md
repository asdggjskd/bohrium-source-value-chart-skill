---
name: source-value-chart
description: Create or edit source-bound scientific charts from supplied tables, papers, or editable SVG. Use for bar, line, scatter, box, heatmap, and multi-panel figures requiring traceable values, editable vectors, annotation checks, and rendered exports.
---

# Source-bound scientific charts

## Workflow
1. Read `/input/case.json`, `/input/task.md`, and every actual supplied material. Treat the task and its `output_contract` as authoritative; never infer scientific values from filenames or domain labels.
2. Run `python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output` from any working directory. Work files may go under `/app/work`.
3. Inspect `probe.json`, sources, editable `chart_spec.json`, actual-render `chart_spec.compiled.json`, `data_map.json`, and `missing_information` in `result.json`. The first run writes a valid partial result early.
4. Compare the uncompiled specification with requested chart type, source rows, units, grouping, panels, style, and edit instructions. Automatic inference is only a draft; never apply a recorded transform twice during reproduction.
5. If any interpretation needs scientific judgement, edit a copy of `chart_spec.json` under `/app/work`, using `schema/chart_spec.schema.json`; then run with `--spec /app/work/chart_spec.json`. Add only exact values transcribed from supplied sources, each with table/column/row locators. For PDF sources, use actual extracted tables or text; never estimate values from pixels.
6. For an existing editable SVG, use the `edit` specification to apply only requested `set_text`/`set_attribute` operations by element ID. Preserve unrelated elements, log old/new values, and supply evidence-backed `annotation_review` for all six checks. Unchanged numeric text can map to its source hash and ID; actual numeric edits still require table/cell sources tied to the final effective text operation. Edit a childless leaf `<tspan>` by its own ID, never overwriting its multi-span parent or any parent with direct rendered children or non-whitespace rendered tail text following a child. Preserve descriptive `<title>`, `<desc>` and `<metadata>` children without counting their contents as visible scientific text. Preserve XML comments but exclude their text from numeric provenance; keep presentation-only edits out of scientific-value counts. A sourced numeric edit must leave its complete text container equal to that value. Never infer values from pixels.
7. Re-run after corrections. Confirm `figure.svg` has real `<text>` and grouped marks, and that `figure.pdf` and `figure.png` are genuine exports from that same SVG.
8. Inspect `annotation_check.json` and `render_audit.json`. All six checks must be `pass`, with explicit not-applicable reasons where relevant. A successful parse alone never justifies `case_status=complete`.
9. Before finishing, verify that `result.json` contains `case_id` and every original `output_contract` key at the root, with the required value types. Correct unresolved fields or leave explicit `missing_information`; never blank or invent them.

## Data and annotation invariants
- The renderer reads numeric positions and displayed numeric labels only from `data_map.json`; do not insert values directly into SVG code.
- Every bar, point, heatmap cell, box statistic, error bar, line vertex, significance mark, and displayed data value needs stable IDs and source operands.
- Keep raw values, normalized values, source file hashes, transformations, number formats, and bidirectional source/mark indexes.
- Never guess SD/SEM/CI, p-values, star meanings, units, or summary sample size. Derive `n` only from explicit fields or requested replicate aggregation.
- Check Chinese glyph coverage before rendering. Use an installed CJK font and record substitution in `result.json`; if coverage is unavailable, block rather than emit tofu boxes or unverified translations.

## Failure modes
| Condition | Required action |
|---|---|
| required case field or usable data missing | write `case_status=blocked` and precise `missing_information`; do not draw a placeholder |
| ambiguous source or chart request | save a partial result, revise the specification from evidence, or report the ambiguity |
| PDF/editor/converter unavailable | use a listed fallback; retain valid artifacts and record any unverified export check |
| annotation or render audit fails | set `case_status=incomplete`, preserve useful artifacts, and state the failed check |
| budget nearly exhausted | keep the valid partial result and existing real artifacts; stop improving |

## Final checks
- `data_map` IDs equal the data-bearing SVG IDs; source-to-mark and mark-to-source lookups agree.
- Axis labels/units, scale, legend order, error meaning, significance, and sample size match the sources and task.
- Preview is non-blank and opens; editability, export dimensions, fonts, sources, and change records are verified.
