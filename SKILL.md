---
name: source-value-chart
description: Create or edit source-bound scientific charts from supplied tables, papers, or editable SVG. Use for bar, line, scatter, box, heatmap, and multi-panel figures requiring traceable values, editable vectors, annotation checks, and rendered exports. Do not use for choosing statistical tests or recovering scientific values from pixels.
---

# Source-bound scientific charts

## Workflow
1. Read `/input/case.json`, `/input/task.md`, and every supplied material. Treat the task and `output_contract` as authoritative; never infer scientific values from filenames, pixels, geometry, fonts, or presentation attributes.
2. Run `python3 /skills/weekly-skill/run.py --case /input/case.json --out /app/output` from any working directory. Work files may go under `/app/work`.
3. Inspect `probe.json`, `source_inventory.json`, editable `chart_spec.json`, actual-render `chart_spec.compiled.json`, `data_map.json`, and `missing_information` in `result.json`. A valid partial result is written early.
4. Compare the uncompiled specification with requested chart type, source rows, units, grouping, panels, style, and edit instructions. Automatic inference is a reviewable draft; never apply a recorded transform twice.
5. If interpretation needs scientific judgement, edit a copy of `chart_spec.json` under `/app/work`, using `schema/chart_spec.schema.json`; rerun with `--spec /app/work/chart_spec.json`. Add only exact source values with table/column/row locators. For PDFs, use actual extracted tables or text.
6. Prefer a usable draft plus nonblocking review issues for ambiguous table/error ownership. Block contradictions, missing scientific provenance, invalid transformations, or tampering; do not silently discard an explicitly requested auxiliary column.
7. For an existing SVG, use `edit` operations by stable element ID and supply evidence-backed `annotation_review` for all six checks. `set_attribute` is presentation-only: data geometry, links, IDs, provenance attributes, external URLs, and unknown attributes are blocked. Text/tspan placement never supplies a scientific value.
8. Re-run after corrections. Confirm real editable text and grouped marks in `figure.svg`, then open the actual `figure.png` and inspect a rendered `figure.pdf` page exported from that same SVG. Do not accept JSON checks as a substitute for final visual review: check clipping, overlap, extreme aspect ratio, legend/series alignment, visible error bars, and unintended omissions.
9. Inspect `annotation_check.json`, `render_audit.json`, `export_report.json`, and `verification.json`. Trace representative raw cells through `source_to_marks` to visible marks, then trace displayed marks back through `mark_to_source`, including derived values, errors, and outliers. Data-ID mapping and measured-layout status are separate.
10. Review every layout record. An `advisory` records a completed adaptation or optional-label fallback and does not alone make the case incomplete. An unresolved overflow, collision, required-label suppression, or other `layout_action_required` record must be corrected or left in `missing_information`.
11. Before finishing, verify every original `output_contract` key at the root of `result.json`, its declared type, and every registered artifact path. Only real nonempty files are registered; unresolved fields remain explicit `missing_information`.

## Data and annotation invariants
- The renderer reads numeric positions and displayed numeric labels only from `data_map.json`; it performs coordinate transforms, not scientific calculations.
- Every plotted mark and auxiliary mark needs stable IDs and source operands. Keep raw values, normalized values, hashes, transformations, formats, and bidirectional source/mark indexes.
- Paired headers such as `A_SD`, `SD_A`, and `A_95% CI` belong to their measurement. Generic errors are shared only when explicitly requested; ambiguous inferred sharing remains unassigned and reviewable. SD/SEM meanings stay per series.
- Group identity uses `series_column`, `series_raw`, and `value_column`, not a composite display name. Raw group identity is type-sensitive, so `"01"` and `1` are distinct. Deliberate display aliases require review. Derived summaries must have one shared operand x/category identity and a matching summary coordinate.
- Mean/median, SD/SEM, affine results, and Tukey/R7 box statistics are independently recomputed even for compiled specifications. Fresh summaries do not inherit replicate errors or significance.
- Missing/non-finite values are omitted and reported, never replaced by zero. `n` is a strict positive signed-64-bit integer, including exact integral strings such as `"3.0"` and `"3e0"`; fractional truncation and resource-exhausting exponent forms are rejected. Never guess SD/SEM/CI, p-values, star meanings, units, or sample size.
- `error_type=NONE` suppresses error bars and prevents automatic auxiliary-column inference. For a directly supplied raw row, a linked error cell is retained as `suppressed_error` evidence rather than plotted. Derived summaries must still agree with their declared statistical recomputation.
- A minimal reviewed source may omit redundant linked snapshots such as `x_raw`, `error_raw`, and `n_raw`; the compiler resolves them from the exact table/row/column and still validates normalized fields. Supplied mismatches remain blocking. `series_raw` remains mandatory for declared group identity.
- Bare `x_unit`/`y_unit` fields are valid. For affine conversion, declare display units and, when useful, `input_unit`/`output_unit`; declared units must agree with source and display.
- Check CJK glyph coverage before rendering and record actual font substitution. Do not substitute unverified machine translations.

## Layout and export
- `style.canvas.auto_fit` defaults to true: declared dimensions are minima, and measured labels/legends/captions can expand the canvas. Heatmap cell growth is bounded so paragraph-length significance text wraps or shrinks instead of forcing an extreme figure width. With `auto_fit=false`, retain dimensions and wrap/reduce where possible.
- Annotation candidates avoid measured text, bars, points, error bars, line connectors, box geometry, axis ticks, and other panels. Optional value labels may be suppressed with an advisory while full values remain in `data-value`, `<title>`, and `data_map.json`; explicit `show_values=true` makes unresolved suppression action-required. Mandatory significance and cell annotations retain their full text.
- PDF checks cover parseability, all-page text/font evidence where available, and text-span page bounds. PNG checks decode pixels for nonblank output. Export evidence does not prove scientific correctness.

## Failure modes
| Condition | Required action |
|---|---|
| required case field or usable data missing | write `case_status=blocked` and precise `missing_information`; no placeholder |
| ambiguous source or chart request | preserve a reviewable draft when safe; otherwise request specification confirmation |
| converter/font inspection unavailable | use implemented fallbacks and record `not_verified`, never claim the check ran |
| advisory layout adaptation | inspect the actual figure and retain the record; it does not alone block completion |
| unresolved annotation/layout issue, or render/export failure | preserve real artifacts, report the specific record, and do not call the result complete |
| budget nearly exhausted | keep the valid partial result and existing real artifacts; stop improving |
