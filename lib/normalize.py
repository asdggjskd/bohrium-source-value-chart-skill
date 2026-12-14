import json
import math
import re
import shutil
import statistics
import subprocess
from collections import OrderedDict
from pathlib import Path

from .util import as_float, deep_merge, format_number, percentile_linear, quote_cell

CHART_ALIASES = {
    "柱状图": "bar", "柱形图": "bar", "条形图": "bar", "bar": "bar", "column": "bar",
    "折线图": "line", "line": "line", "散点图": "scatter", "scatter": "scatter",
    "箱线图": "box", "箱形图": "box", "box": "box", "boxplot": "box",
    "热图": "heatmap", "heatmap": "heatmap", "heat map": "heatmap"
}
ERROR_NAMES = {"sd": "SD", "std": "SD", "standard deviation": "SD", "sem": "SEM", "se": "SEM", "ci95": "CI95", "95% ci": "CI95", "ci90": "CI90", "ci99": "CI99"}
ERROR_COLUMN_NAMES = set(ERROR_NAMES) | {"error", "err", "error_bar", "errorbar"}
SUPPORTED_BOX_METHOD = "Tukey 1.5*IQR whiskers; linear (R type 7) quartiles"


def _chart_config(case):
    for key in ("chart_spec", "chart", "plot", "figure"):
        value = case.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _chart_type(value):
    if not value:
        return None
    text = str(value).strip().lower()
    if text in CHART_ALIASES:
        return CHART_ALIASES[text]
    for name, chart_type in CHART_ALIASES.items():
        if name in text:
            return chart_type
    return None


def _task_chart_type(task_text):
    lowered = (task_text or "").lower()
    for name in ("boxplot", "box", "heatmap", "scatter", "line", "bar", "箱线图", "箱形图", "热图", "散点图", "折线图", "柱状图"):
        if name in lowered:
            return _chart_type(name)
    return None


def _clean_name(value):
    text = str(value or "").strip().lower()
    text = re.sub(r"\([^)]*\)|\[[^]]*]", "", text)
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", text).strip("_")


def _exact_column(columns, requested):
    if requested in columns:
        return requested
    if requested is not None:
        matches = [column for column in columns if _clean_name(column) == _clean_name(requested)]
        return matches[0] if len(matches) == 1 else None
    return None


def _numeric_counts(table):
    counts = {}
    for column in table["columns"]:
        present = [row["values"].get(column) for row in table["rows"] if row["values"].get(column) not in (None, "")]
        numeric = [as_float(value) for value in present]
        counts[column] = sum(value is not None for value in numeric)
    return counts


def _table_choice(config, tables, issues):
    requested = config.get("table") or config.get("table_name") or config.get("source_table")
    if requested:
        matches = [table for table in tables if table["name"] == requested or table["name"].endswith("#" + str(requested))]
        if len(matches) != 1:
            issues.append({"field": "table", "reason": "requested table is absent or ambiguous: %s" % requested})
            return None
        return matches[0]
    requested_columns = []
    for key in ("x_column", "y_column", "value_column", "series_column", "group_by", "color_column", "column_column", "n_column", "error_column", "significance_column"):
        value = config.get(key)
        if isinstance(value, str):
            requested_columns.append(value)
    for key in ("y_columns", "value_columns"):
        value = config.get(key)
        if isinstance(value, str):
            requested_columns.append(value)
        elif isinstance(value, list):
            requested_columns.extend(str(item) for item in value)
    ranked = []
    for table in tables:
        counts = _numeric_counts(table)
        score = sum(1 for count in counts.values() if count)
        if score and table["rows"]:
            matched = sum(1 for column in requested_columns if _exact_column(table["columns"], column))
            embedded_priority = 1 if table.get("embedded") else 0
            ranked.append((matched, embedded_priority, score, len(table["rows"]), table))
    if not ranked:
        issues.append({"field": "source_data", "reason": "no table with numeric values was found in supplied materials"})
        return None
    if requested_columns:
        best_match = max(item[0] for item in ranked)
        finalists = [item for item in ranked if item[0] == best_match]
        if best_match == 0:
            issues.append({"field": "source_data", "reason": "none of the candidate tables contains the explicitly requested columns"})
            return None
        if len(finalists) > 1 and best_match < len(set(requested_columns)):
            issues.append({"field": "source_data", "reason": "multiple candidate tables match only part of the requested column set; specify table explicitly"})
            return None
        ranked = finalists
    ranked.sort(key=lambda item: (item[0], item[1], item[2], item[3], item[4]["name"]), reverse=True)
    return ranked[0][4]


def _task_error_type(task_text):
    text = (task_text or "").lower()
    for token, error_type in (("sem", "SEM"), ("standard error", "SEM"), ("s.e.m.", "SEM"), ("sd", "SD"), ("standard deviation", "SD"), ("95% ci", "CI95"), ("ci95", "CI95")):
        if token in text:
            return error_type
    return None


def _error_type(value):
    if not value:
        return None
    return ERROR_NAMES.get(str(value).strip().lower(), str(value).strip().upper())


def _error_column(columns, y_column, requested=None):
    explicit = _exact_column(columns, requested)
    if explicit:
        return explicit
    candidates = []
    for column in columns:
        cleaned = _clean_name(column)
        if cleaned in ERROR_COLUMN_NAMES:
            candidates.append(column)
        y_clean = _clean_name(y_column)
        for token in ERROR_NAMES:
            if cleaned in {y_clean + "_" + token, token + "_" + y_clean}:
                return column
    return candidates[0] if len(candidates) == 1 else None


def _paired_error_owner(columns, candidate):
    """Return the measurement column paired with a suffix/prefix error column."""
    cleaned = _clean_name(candidate)
    for token in ERROR_NAMES:
        base = None
        if cleaned.endswith("_" + token):
            base = cleaned[:-(len(token) + 1)]
        elif cleaned.startswith(token + "_"):
            base = cleaned[len(token) + 1:]
        if base:
            matches = [column for column in columns if column != candidate and _clean_name(column) == base]
            if len(matches) == 1:
                return matches[0]
    return None


def _column_error_type(column):
    if not column:
        return None
    cleaned = _clean_name(column)
    direct = ERROR_NAMES.get(cleaned)
    if direct:
        return direct
    for token, meaning in ERROR_NAMES.items():
        if cleaned.endswith("_" + token) or cleaned.startswith(token + "_"):
            return meaning
    return None


def _n_column(columns, requested=None):
    explicit = _exact_column(columns, requested)
    if explicit:
        return explicit
    return next((column for column in columns if _clean_name(column) in {"n", "sample_size", "samplesize", "replicates"}), None)


def _significance_column(columns, requested=None):
    explicit = _exact_column(columns, requested)
    if explicit:
        return explicit
    return next((column for column in columns if _clean_name(column) in {"significance", "sig", "stars", "significance_mark"}), None)


def _row_source(table, row, y_column, x_column=None, error_column=None, n_column=None, significance_column=None):
    values = row["values"]
    source = {
        "table": table["name"], "file": table["file"], "column": y_column,
        "row": int(row["row"]), "raw_value": values.get(y_column), "quote": row.get("quote", "")
    }
    if x_column:
        source.update({"x_column": x_column, "x_raw": values.get(x_column)})
    if error_column:
        source.update({"error_column": error_column, "error_raw": values.get(error_column)})
    if n_column:
        source.update({"n_column": n_column, "n_raw": values.get(n_column)})
    if significance_column:
        source.update({"significance_column": significance_column, "significance_raw": values.get(significance_column)})
    return source


def _base_panel(config, chart_type, case_id):
    panel = dict(config)
    panel["panel_id"] = str(config.get("panel_id") or "panel_1")
    panel["chart_type"] = chart_type
    panel.setdefault("title", str(config.get("title") or ""))
    panel.setdefault("x_label", str(config.get("x_label") or ""))
    panel.setdefault("y_label", str(config.get("y_label") or ""))
    panel.setdefault("show_values", bool(config.get("show_values", chart_type == "bar")))
    panel["case_id"] = case_id
    return panel


def infer_spec(case, tables, task_text):
    issues = []
    notes = []

    def report_omitted(source_table, source_row, value_column, quantity="selected y"):
        issues.append({"field": "source_data.%s.row%s.%s" % (source_table["name"], source_row["row"], value_column), "reason": "row omitted because %s is missing, non-numeric, or non-finite; no zero or categorical coordinate was substituted" % quantity, "raw_value": source_row["values"].get(value_column), "blocking": False})

    case_id = str(case.get("case_id") or case.get("id") or "missing_information")
    config = _chart_config(case)
    direct = case.get("panels") if isinstance(case.get("panels"), list) else config.get("panels")
    if isinstance(direct, list):
        spec = {"case_id": case_id, "panels": direct, "title": config.get("title", case.get("title", "")), "caption": config.get("caption", ""), "review_status": "source_direct", "inference": {"assumptions": []}}
        for index, panel in enumerate(spec["panels"], 1):
            panel.setdefault("panel_id", "panel_%d" % index)
            panel["chart_type"] = _chart_type(panel.get("chart_type") or panel.get("type"))
        return spec, issues, notes
    if isinstance(config.get("series"), list):
        chart_type = _chart_type(config.get("chart_type") or config.get("type")) or _task_chart_type(task_text)
        if not chart_type:
            issues.append({"field": "chart_type", "reason": "explicit series supplied without a supported chart type"})
            chart_type = "bar"
        spec = {"case_id": case_id, "title": config.get("title", ""), "caption": config.get("caption", ""), "panels": [_base_panel(config, chart_type, case_id)], "style": config.get("style", {}), "edit": config.get("edit"), "review_status": "source_direct", "inference": {"assumptions": []}}
        return spec, issues, notes
    if isinstance(config.get("edit"), dict):
        return {"case_id": case_id, "edit": config["edit"], "panels": config.get("panels", []), "review_status": "source_direct"}, issues, notes

    table = _table_choice(config, tables, issues)
    if table is None:
        return {"case_id": case_id, "panels": [], "review_status": "blocked"}, issues, notes
    columns = table["columns"]
    counts = _numeric_counts(table)
    numeric_columns = [column for column in columns if counts[column]]
    categorical_columns = [column for column in columns if not counts[column] and any(row["values"].get(column) not in (None, "") for row in table["rows"])]
    requested_type = _chart_type(config.get("chart_type") or config.get("type")) or _task_chart_type(task_text)
    review = "source_direct" if requested_type else "inferred_requires_confirmation"
    chart_type = requested_type or ("bar" if categorical_columns else "scatter")
    if not requested_type:
        notes.append("Chart type inferred from column types; rerun with --spec to confirm.")
    x_requested = config.get("x_column") or config.get("x")
    x_column = _exact_column(columns, x_requested)
    if x_requested and not x_column:
        issues.append({"field": "x_column", "reason": "requested x column not found: %s" % x_requested})
        x_column = None
    group_requested = config.get("series_column") or config.get("group_by")
    group_column = _exact_column(columns, group_requested)
    if group_requested and not group_column:
        issues.append({"field": "series_column", "reason": "requested grouping column not found: %s" % group_requested})

    excluded = {column for column in (group_column,) if column}
    n_col_guess = _n_column(columns, config.get("n_column"))
    sig_col_guess = _significance_column(columns, config.get("significance_column"))
    if n_col_guess:
        excluded.add(n_col_guess)
    if sig_col_guess:
        excluded.add(sig_col_guess)
    if chart_type == "heatmap":
        category_candidates = [column for column in categorical_columns if column not in excluded]
        x_column = x_column or (category_candidates[0] if category_candidates else None)
        color_column = _exact_column(columns, config.get("color_column") or config.get("column_column"))
        color_column = color_column or next((column for column in category_candidates if column != x_column), None)
        value_column = _exact_column(columns, config.get("y_column") or config.get("value_column")) or next((column for column in numeric_columns if column not in {n_col_guess}), None)
        if not x_column or not color_column or not value_column:
            issues.append({"field": "heatmap_mapping", "reason": "heatmap requires two categorical columns and one numeric value column; use an explicit spec"})
            return {"case_id": case_id, "panels": [], "review_status": "blocked"}, issues, notes
        rows_by_group = OrderedDict()
        for row in table["rows"]:
            group = quote_cell(row["values"].get(color_column))
            y = as_float(row["values"].get(value_column))
            if y is None or not math.isfinite(y):
                report_omitted(table, row, value_column)
                continue
            rows_by_group.setdefault(group, []).append({"x": row["values"].get(x_column), "y": y, "source": dict(_row_source(table, row, value_column, x_column), series_column=color_column, series_raw=row["values"].get(color_column))})
        series = [{"name": name, "rows": rows} for name, rows in rows_by_group.items()]
        panel = _base_panel(config, chart_type, case_id)
        panel.update({"x_label": panel["x_label"] or x_column, "y_label": panel["y_label"] or color_column, "series": series, "color_label": value_column})
        return {"case_id": case_id, "title": config.get("title", ""), "caption": config.get("caption", ""), "panels": [panel], "style": config.get("style", {}), "review_status": review, "inference": {"assumptions": notes, "table": table["name"]}}, issues, notes

    if not x_column:
        if chart_type == "scatter":
            x_column = _exact_column(columns, config.get("x_column")) or next((column for column in numeric_columns if column not in excluded), None)
        else:
            x_column = next((column for column in categorical_columns if column not in excluded), None)
            if x_column is None and numeric_columns:
                x_column = numeric_columns[0]
    excluded.add(x_column)
    y_requested = config.get("y_columns") or config.get("value_columns")
    if isinstance(y_requested, str):
        y_requested = [y_requested]
    if y_requested:
        y_columns = [_exact_column(columns, column) for column in y_requested]
        missing = [requested for requested, resolved in zip(y_requested, y_columns) if not resolved]
        if missing:
            issues.append({"field": "y_columns", "reason": "requested y columns not found: %s" % ", ".join(map(str, missing))})
        y_columns = [column for column in y_columns if column]
    else:
        single_y = _exact_column(columns, config.get("y_column") or config.get("value_column"))
        if single_y:
            y_columns = [single_y]
        elif chart_type == "scatter" and x_column in numeric_columns:
            y_columns = [column for column in numeric_columns if column != x_column and column not in excluded][:1]
        else:
            y_columns = []
            for column in numeric_columns:
                if column in excluded or _error_column(columns, column) == column or column == n_col_guess or _paired_error_owner(columns, column):
                    continue
                if _clean_name(column) in ERROR_COLUMN_NAMES:
                    continue
                y_columns.append(column)
    if not y_columns:
        issues.append({"field": "y_columns", "reason": "no usable numeric y column could be identified"})
        return {"case_id": case_id, "panels": [], "review_status": "blocked"}, issues, notes

    error_columns_by_y = {column: _error_column(columns, column, config.get("error_column")) for column in y_columns}
    error_owners = {}
    for y_column, error_column in error_columns_by_y.items():
        if error_column:
            error_owners.setdefault(error_column, []).append(y_column)
    shared_error_columns = {column: owners for column, owners in error_owners.items() if len(owners) > 1}
    if shared_error_columns:
        issues.append({
            "field": "error_column",
            "reason": "one error column is ambiguously shared by multiple measurement columns; provide uniquely paired error columns or explicit per-series source bindings",
            "details": shared_error_columns, "blocking": True
        })
    declared_error_types = {_column_error_type(column) for column in error_columns_by_y.values() if column}

    numeric_x_required = chart_type == "scatter" or (chart_type == "line" and x_column in numeric_columns)
    grouped = OrderedDict()
    if group_column:
        for y_column in y_columns:
            error_col = error_columns_by_y[y_column]
            n_col = _n_column(columns, config.get("n_column"))
            sig_col = _significance_column(columns, config.get("significance_column"))
            for row in table["rows"]:
                x_value = as_float(row["values"].get(x_column))
                if numeric_x_required and (x_value is None or not math.isfinite(x_value)):
                    report_omitted(table, row, x_column, "selected numeric x")
                    continue
                y = as_float(row["values"].get(y_column))
                if y is None or not math.isfinite(y):
                    report_omitted(table, row, y_column)
                    continue
                group_name = "%s | %s" % (quote_cell(row["values"].get(group_column)), y_column) if len(y_columns) > 1 else quote_cell(row["values"].get(group_column))
                item = {
                    "x": row["values"].get(x_column), "y": y,
                    "err": as_float(row["values"].get(error_col)) if error_col else None,
                    "n": int(as_float(row["values"].get(n_col))) if n_col and as_float(row["values"].get(n_col)) is not None else None,
                    "significance": quote_cell(row["values"].get(sig_col)) if sig_col and row["values"].get(sig_col) is not None else None,
                    "source": dict(_row_source(table, row, y_column, x_column, error_col, n_col, sig_col), series_column=group_column, series_raw=row["values"].get(group_column))
                }
                grouped.setdefault((group_name, error_col, n_col, sig_col), []).append(item)
    else:
        for y_column in y_columns:
            error_col = error_columns_by_y[y_column]
            n_col = _n_column(columns, config.get("n_column"))
            sig_col = _significance_column(columns, config.get("significance_column"))
            rows = []
            for row in table["rows"]:
                x_value = as_float(row["values"].get(x_column))
                if numeric_x_required and (x_value is None or not math.isfinite(x_value)):
                    report_omitted(table, row, x_column, "selected numeric x")
                    continue
                y = as_float(row["values"].get(y_column))
                if y is None or not math.isfinite(y):
                    report_omitted(table, row, y_column)
                    continue
                item = {"x": row["values"].get(x_column), "y": y, "source": _row_source(table, row, y_column, x_column, error_col, n_col, sig_col)}
                if error_col:
                    item["err"] = as_float(row["values"].get(error_col))
                if n_col and as_float(row["values"].get(n_col)) is not None:
                    item["n"] = int(as_float(row["values"].get(n_col)))
                if sig_col and row["values"].get(sig_col) is not None:
                    item["significance"] = quote_cell(row["values"].get(sig_col))
                rows.append(item)
            grouped[(y_column, error_col, n_col, sig_col)] = rows
    series = []
    for (name, error_col, n_col, sig_col), rows in grouped.items():
        entry = {"name": name, "rows": rows}
        series.append(entry)
    error_type = _error_type(config.get("error_type")) or _task_error_type(task_text)
    if not error_type and len(declared_error_types) == 1:
        error_type = next(iter(declared_error_types))
    elif not error_type and len(declared_error_types) > 1:
        issues.append({"field": "error_type", "reason": "measurement columns declare different error meanings; provide explicit per-series error semantics", "types": sorted(declared_error_types), "blocking": True})
    panel = _base_panel(config, chart_type, case_id)
    panel.update({
        "x_label": panel["x_label"] or x_column,
        "y_label": panel["y_label"] or (y_columns[0] if len(y_columns) == 1 else "Value"),
        "series": series, "series_column": group_column, "error_type": error_type, "aggregate": config.get("aggregate"),
        "box_method": config.get("box_method"), "significance_meaning": config.get("significance_meaning"),
        "x_scale": config.get("x_scale", "linear"), "y_scale": config.get("y_scale", "linear")
    })
    spec = {"case_id": case_id, "title": config.get("title", ""), "caption": config.get("caption", ""), "number_format": config.get("number_format", ".12g"), "panels": [panel], "style": config.get("style", {}), "review_status": review, "inference": {"assumptions": notes, "table": table["name"], "x_column": x_column, "y_columns": y_columns}}
    return spec, issues, notes


def prepare_spec(raw_spec, case_id, confirmed=False):
    spec = json.loads(json.dumps(raw_spec, ensure_ascii=False))
    spec["case_id"] = str(spec.get("case_id") or case_id)
    spec.setdefault("title", "")
    spec.setdefault("caption", "")
    spec.setdefault("number_format", ".12g")
    if confirmed:
        spec["review_status"] = "agent_confirmed"
    else:
        spec.setdefault("review_status", "source_direct")
    panels = spec.get("panels") or []
    for index, panel in enumerate(panels, 1):
        panel.setdefault("panel_id", "panel_%d" % index)
        panel["chart_type"] = _chart_type(panel.get("chart_type") or panel.get("type"))
        panel.setdefault("series", [])
        panel.setdefault("x_scale", "linear")
        panel.setdefault("y_scale", "linear")
        panel.setdefault("show_values", panel["chart_type"] == "bar")
        for s_index, series in enumerate(panel["series"], 1):
            series.setdefault("name", "series_%d" % s_index)
            series.setdefault("series_id", "s%d" % s_index)
            for row in series.get("rows", []):
                row.setdefault("source", {})
    return spec


def _append_transformation(source, transformation):
    result = dict(source or {})
    chain = list(result.get("transformation_chain") or [])
    if result.get("transformation") and (not chain or chain[-1] != result["transformation"]):
        chain.append(result["transformation"])
    chain.append(transformation)
    result["transformation"] = transformation
    result["transformation_chain"] = chain
    return result


def _aggregate_rows(panel, issues):
    aggregation = panel.get("aggregate")
    if not aggregation:
        return
    statistic = str(aggregation.get("statistic", "mean")).lower()
    if statistic not in {"mean", "median"}:
        issues.append({"field": "aggregate.statistic", "reason": "unsupported aggregate statistic: %s" % statistic})
        return
    error_request = aggregation.get("error_type") if "error_type" in aggregation else panel.get("error_type")
    error_type = _error_type(error_request)
    if error_type == "NONE":
        error_type = None
    if error_request and error_type not in {"SD", "SEM"}:
        issues.append({"field": "aggregate.error_type", "reason": "aggregate error type %s is not supported without supplied interval bounds; use raw/source-provided CI bounds instead" % error_type, "blocking": True})
        return
    for series in panel.get("series", []):
        groups = OrderedDict()
        for row in series.get("rows", []):
            groups.setdefault(json.dumps(row.get("x"), ensure_ascii=False, sort_keys=True), []).append(row)
        compiled = []
        for group_rows in groups.values():
            numeric = [(row, as_float(row.get("y"))) for row in group_rows]
            for row, value in numeric:
                if value is None or not math.isfinite(value):
                    source = row.get("source", {})
                    issues.append({"field": "panels.%s.%s.aggregate" % (panel.get("panel_id"), series.get("name")), "reason": "replicate excluded from aggregate because y is missing, non-numeric, or non-finite", "table": source.get("table"), "file": source.get("file"), "column": source.get("column"), "row": source.get("row"), "raw_value": row.get("y"), "blocking": False})
            valid = [(row, value) for row, value in numeric if value is not None and math.isfinite(value)]
            if not valid:
                continue
            values = [value for _, value in valid]
            center = statistics.mean(values) if statistic == "mean" else statistics.median(values)
            n = len(values)
            err = None
            if error_type in {"SD", "SEM"} and n < 2:
                issues.append({"field": "panels.%s.%s.aggregate" % (panel.get("panel_id"), series.get("name")), "reason": "sample SD/SEM is undefined for n=1 at %s; no zero error bar was invented" % group_rows[0].get("x"), "blocking": True})
                continue
            if error_type in {"SD", "SEM"}:
                sd = statistics.stdev(values)
                err = sd if error_type == "SD" else sd / math.sqrt(n)
            base = dict(valid[0][0])
            operands = [row.get("source", {}) for row, _ in valid]
            base.update({
                "y": center, "err": err, "n": n,
                "source": _append_transformation(dict(base.get("source", {}), raw_value=[row.get("source", {}).get("raw_value") for row, _ in valid], operands=operands),
                                                 {"operation": statistic, "operand_count": n, "missing_excluded": len(numeric) - n, "error": error_type})
            })
            compiled.append(base)
        series["rows"] = compiled
        if error_type:
            series["error_type"] = error_type
    panel["aggregation_applied"] = {"statistic": statistic, "error_type": error_type}


def _box_rows(panel, issues):
    if panel.get("chart_type") != "box":
        return
    method = panel.get("box_method") or SUPPORTED_BOX_METHOD
    if method != SUPPORTED_BOX_METHOD:
        issues.append({"field": "panels.%s.box_method" % panel.get("panel_id"), "reason": "unsupported box method; supported method is %s" % SUPPORTED_BOX_METHOD, "blocking": True})
        return
    for series in panel.get("series", []):
        if any(isinstance(row.get("box"), dict) for row in series.get("rows", [])):
            issues.append({"field": "panels.%s.%s.box" % (panel.get("panel_id"), series.get("name")), "reason": "precomputed box statistics are not accepted without raw replicate operands; supply raw rows for deterministic recomputation", "blocking": True})
            continue
        groups = OrderedDict()
        for row in series.get("rows", []):
            groups.setdefault(json.dumps(row.get("x"), ensure_ascii=False, sort_keys=True), []).append(row)
        compiled = []
        for group_rows in groups.values():
            box_operands = [(row, as_float(row.get("y"))) for row in group_rows]
            for row, value in box_operands:
                if value is None or not math.isfinite(value):
                    source = row.get("source", {})
                    issues.append({"field": "panels.%s.%s.box" % (panel.get("panel_id"), series.get("name")), "reason": "replicate excluded from box statistics because y is missing, non-numeric, or non-finite", "table": source.get("table"), "file": source.get("file"), "column": source.get("column"), "row": source.get("row"), "raw_value": row.get("y"), "blocking": False})
            valid = [(row, value) for row, value in box_operands if value is not None and math.isfinite(value)]
            values = [value for _, value in valid]
            if not values:
                continue
            q1 = percentile_linear(values, 0.25)
            median = percentile_linear(values, 0.5)
            q3 = percentile_linear(values, 0.75)
            iqr = q3 - q1
            low_candidates = [value for value in values if value >= q1 - 1.5 * iqr]
            high_candidates = [value for value in values if value <= q3 + 1.5 * iqr]
            low = min(low_candidates) if low_candidates else min(values)
            high = max(high_candidates) if high_candidates else max(values)
            outliers = []
            for row, value in valid:
                if value < low or value > high:
                    outliers.append({"value": value, "source": row.get("source", {})})
            base = dict(valid[0][0])
            base.update({"box": {"q1": q1, "median": median, "q3": q3, "whisker_low": low, "whisker_high": high, "outliers": outliers}, "n": len(values), "source": _append_transformation(dict(base.get("source", {}), raw_value=[row.get("source", {}).get("raw_value") for row, _ in valid], operands=[row.get("source", {}) for row, _ in valid]), {"operation": "boxplot", "method": method, "n": len(values), "missing_excluded": len(box_operands) - len(valid)})})
            compiled.append(base)
        series["rows"] = compiled
    panel["box_method"] = method


def _apply_transforms(spec, issues):
    for panel in spec.get("panels", []):
        for series in panel.get("series", []):
            transform = series.get("transform") or panel.get("transform")
            if not transform:
                continue
            factor = float(transform.get("scale", 1.0))
            offset = float(transform.get("offset", 0.0))
            if not math.isfinite(factor) or not math.isfinite(offset) or factor == 0:
                issues.append({"field": "panels.%s.%s.transform" % (panel.get("panel_id"), series.get("name")), "reason": "affine scale must be finite and nonzero, offset must be finite", "blocking": True})
                continue
            for row in series.get("rows", []):
                original = as_float(row.get("y"))
                if original is None:
                    continue
                original_error = as_float(row.get("err"))
                row["y"] = original * factor + offset
                if original_error is not None:
                    row["err"] = original_error * abs(factor)
                row["source"] = _append_transformation(row.get("source", {}), {"operation": "affine", "scale": factor, "offset": offset, "untransformed_value": original, "untransformed_error": original_error})
        _aggregate_rows(panel, issues)
        _box_rows(panel, issues)


def _same_raw(left, right):
    if quote_cell(left) == quote_cell(right):
        return True
    lnum, rnum = as_float(left), as_float(right)
    return lnum is not None and rnum is not None and lnum == rnum


def _close_number(left, right):
    left, right = as_float(left), as_float(right)
    return left is not None and right is not None and math.isclose(left, right, rel_tol=1e-10, abs_tol=1e-12)


def _apply_affine_chain(source, raw_value, error_magnitude=False):
    current = as_float(raw_value)
    if current is None or not math.isfinite(current):
        raise ValueError("a finite numeric operand is required")
    transformation = source.get("transformation") or {}
    chain = source.get("transformation_chain") or ([transformation] if transformation else [])
    for step in chain:
        if step.get("operation") != "affine":
            raise ValueError("unsupported derived operation: %s" % step.get("operation"))
        factor, offset = as_float(step.get("scale", 1.0)), as_float(step.get("offset", 0.0))
        if factor is None or offset is None or not math.isfinite(factor) or not math.isfinite(offset) or factor == 0:
            raise ValueError("affine scale must be finite and nonzero; offset must be finite")
        current = current * abs(factor) if error_magnitude else current * factor + offset
    return current


def _validate_derived_row(row, label, issues):
    """Recompute supported transformations instead of trusting their stated results."""
    source = row.get("source") if isinstance(row.get("source"), dict) else {}
    transformation = source.get("transformation") or {}
    operation = transformation.get("operation")
    operands = source.get("operands")
    if operation in {"mean", "median"} and isinstance(operands, list) and operands:
        try:
            values = [_apply_affine_chain(operand, operand.get("raw_value")) if isinstance(operand, dict) else None for operand in operands]
        except (ValueError, TypeError) as exc:
            issues.append({"field": label + ".operands", "reason": "aggregate operand derivation could not be verified: %s" % exc, "blocking": True})
            return
        if any(value is None or not math.isfinite(value) for value in values):
            issues.append({"field": label + ".operands", "reason": "aggregate operands must all be finite numeric values", "blocking": True})
            return
        expected = statistics.mean(values) if operation == "mean" else statistics.median(values)
        if not _close_number(row.get("y"), expected):
            issues.append({"field": label + ".y", "reason": "plotted value does not equal the recomputed %s of its source operands" % operation, "expected": expected, "actual": row.get("y"), "blocking": True})
        if type(row.get("n")) is not int or row.get("n") != len(values) or transformation.get("operand_count") != len(values):
            issues.append({"field": label + ".n", "reason": "declared aggregate sample size differs from the verified operand count", "expected": len(values), "blocking": True})
        error_type = transformation.get("error")
        if error_type not in (None, "SD", "SEM"):
            issues.append({"field": label + ".err", "reason": "unsupported aggregate error declaration: %s" % error_type, "blocking": True})
            return
        expected_error = None
        if error_type in {"SD", "SEM"}:
            if len(values) < 2:
                issues.append({"field": label + ".err", "reason": "sample SD/SEM cannot be recomputed for fewer than two operands", "blocking": True})
                return
            expected_error = statistics.stdev(values)
            if error_type == "SEM":
                expected_error /= math.sqrt(len(values))
        if expected_error is None:
            if row.get("err") is not None:
                issues.append({"field": label + ".err", "reason": "an error bar was added without a supported aggregate error declaration", "blocking": True})
        elif not _close_number(row.get("err"), expected_error):
            issues.append({"field": label + ".err", "reason": "error magnitude does not equal the recomputed %s of its source operands" % error_type, "expected": expected_error, "actual": row.get("err"), "blocking": True})
    elif operation == "affine" and not operands:
        try:
            expected = _apply_affine_chain(source, source.get("raw_value"))
        except (ValueError, TypeError) as exc:
            issues.append({"field": label + ".transformation", "reason": "affine verification failed: %s" % exc, "blocking": True})
            return
        if not _close_number(row.get("y"), expected):
            issues.append({"field": label + ".y", "reason": "plotted value differs from its declared affine transformation", "expected": expected, "actual": row.get("y"), "blocking": True})


def _manifest_source_text(entry):
    path = Path(entry.get("path", ""))
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            try:
                fitz = __import__("fitz")
            except ImportError:
                fitz = __import__("pymupdf")
            document = fitz.open(str(path))
            text = "\n".join(page.get_text() for page in document)
            document.close()
            return text, "pdf_text_exact"
        except Exception:
            executable = shutil.which("pdftotext")
            if executable:
                try:
                    completed = subprocess.run([executable, str(path), "-"], capture_output=True, timeout=45, check=False)
                    if completed.returncode == 0:
                        return completed.stdout.decode("utf-8", errors="replace"), "pdftotext_exact"
                except (OSError, subprocess.SubprocessError):
                    pass
            return None, "pdf_text_unavailable"
    try:
        data = path.read_bytes()
        for encoding in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                return data.decode(encoding), "manifest_text_exact"
            except UnicodeDecodeError:
                continue
    except OSError:
        pass
    return None, "manifest_text_unavailable"


def validate_sources(spec, tables, manifest=None):
    issues = []
    evidence = []
    text_cache = {}

    def validate_operand(source, label, normalized=None, series_name=None, panel_declares_group=False):
        if not isinstance(source, dict):
            issues.append({"field": label, "reason": "source locator is not an object", "blocking": True})
            return
        required = [key for key in ("table", "column", "row", "raw_value") if key not in source]
        if required:
            issues.append({"field": label, "reason": "missing source fields: %s" % ", ".join(required), "blocking": True})
            return
        matches = [table for table in tables if table["name"] == source.get("table") or table["name"].endswith("#" + str(source.get("table")))]
        if len(matches) != 1:
            if not source.get("quote"):
                issues.append({"field": label, "reason": "source table is absent or ambiguous: %s" % source.get("table"), "blocking": True})
                return
            raw = quote_cell(source.get("raw_value"))
            quote = str(source.get("quote"))
            if raw and raw not in quote:
                issues.append({"field": label, "reason": "raw value does not occur in supplied source quote", "blocking": True})
                return
            file_value = str(source.get("file") or "").replace("\\", "/")
            candidates = [entry for entry in (manifest or []) if entry.get("read_status") == "available" and (entry.get("name") == file_value or Path(entry.get("path", "")).name == Path(file_value).name)]
            if len(candidates) != 1:
                issues.append({"field": label, "reason": "unstructured quote is not bound to exactly one supplied source file: %s" % file_value, "blocking": True})
                return
            entry = candidates[0]
            if source.get("sha256") and source.get("sha256") != entry.get("sha256"):
                issues.append({"field": label, "reason": "source SHA256 does not match supplied file", "blocking": True})
                return
            cache_key = entry.get("sha256") or entry.get("path")
            if cache_key not in text_cache:
                text_cache[cache_key] = _manifest_source_text(entry)
            source_text, method = text_cache[cache_key]
            normalized_source = re.sub(r"\s+", " ", source_text or "").strip()
            normalized_quote = re.sub(r"\s+", " ", quote).strip()
            if not normalized_source or normalized_quote not in normalized_source:
                issues.append({"field": label, "reason": "quote could not be found verbatim (after whitespace normalization) in the registered source", "blocking": True})
                return
            evidence.append({"claim": label + " transcribed from a verified supplied source", "field": source.get("column"), "row": source.get("row"), "page": source.get("page"), "file": source.get("file"), "file_sha256": entry.get("sha256"), "quote": quote, "verification": method})
            return
        table = matches[0]
        rows = [row for row in table["rows"] if int(row["row"]) == int(source.get("row", -1))]
        if not rows or source.get("column") not in rows[0]["values"]:
            issues.append({"field": label, "reason": "source row/column not found: %s row %s column %s" % (table["name"], source.get("row"), source.get("column")), "blocking": True})
            return
        actual = rows[0]["values"][source["column"]]
        if not _same_raw(actual, source.get("raw_value")):
            issues.append({"field": label, "reason": "raw_value mismatch at %s row %s column %s" % (table["name"], source.get("row"), source.get("column")), "blocking": True})
            return
        evidence.append({"claim": "%s = %s" % (source["column"], quote_cell(actual)), "row": int(source["row"]), "field": source["column"], "table": table["name"], "file": table["file"], "quote": quote_cell(actual), "verification": "exact_cell_match"})
        linked = (("x_raw", "x_column"), ("error_raw", "error_column"), ("n_raw", "n_column"), ("significance_raw", "significance_column"), ("series_raw", "series_column"))
        for raw_key, column_key in linked:
            if source.get(column_key):
                column = source[column_key]
                if column not in rows[0]["values"]:
                    issues.append({"field": label, "reason": "linked source column not found: %s" % column, "blocking": True})
                elif raw_key in source and not _same_raw(rows[0]["values"][column], source[raw_key]):
                    issues.append({"field": label, "reason": "linked raw value mismatch in column %s" % column, "blocking": True})
                else:
                    linked_actual = rows[0]["values"][column]
                    evidence.append({"claim": "%s = %s" % (column, quote_cell(linked_actual)), "row": int(source["row"]), "field": column, "table": table["name"], "file": table["file"], "quote": quote_cell(linked_actual), "verification": "exact_linked_cell_match"})
        if normalized is not None:
            comparisons = [("x", "x_raw", "x_column"), ("n", "n_raw", "n_column"), ("significance", "significance_raw", "significance_column")]
            for field, raw_key, column_key in comparisons:
                if source.get(column_key) and raw_key in source and normalized.get(field) is not None and not _same_raw(normalized.get(field), source.get(raw_key)):
                    issues.append({"field": label + "." + field, "reason": "normalized field does not match linked source cell", "blocking": True})
            if source.get("error_column"):
                expected_error = as_float(source.get("error_raw"))
                if expected_error is None or not math.isfinite(expected_error) or normalized.get("err") is None:
                    issues.append({"field": label + ".err", "reason": "selected error cell is missing, non-numeric, non-finite, or was not propagated to an error bar", "raw_value": source.get("error_raw"), "blocking": False})
                else:
                    transform = source.get("transformation") or {}
                    if transform.get("operation") == "affine":
                        try:
                            expected_error = _apply_affine_chain(source, expected_error, error_magnitude=True)
                        except (ValueError, TypeError) as exc:
                            issues.append({"field": label + ".err", "reason": "error transformation could not be verified: %s" % exc, "blocking": True})
                            expected_error = None
                    if expected_error is not None and not _same_raw(normalized.get("err"), expected_error):
                        issues.append({"field": label + ".err", "reason": "error magnitude does not match linked source cell and declared transformation", "blocking": True})
            if source.get("series_column") and series_name is not None:
                group = quote_cell(source.get("series_raw"))
                allowed_names = {group, group + " | " + quote_cell(source.get("column"))}
                if quote_cell(series_name) not in allowed_names:
                    issues.append({"field": label + ".series", "reason": "series name does not match the linked group cell (and, when present, measurement column)", "allowed_names": sorted(allowed_names), "actual": quote_cell(series_name), "blocking": True})
        if panel_declares_group and not source.get("series_column"):
            issues.append({"field": label + ".series", "reason": "a declared grouped panel must bind every plotted row to its source group column", "blocking": True})

    for panel in spec.get("panels", []):
        for series in panel.get("series", []):
            for row_index, row in enumerate(series.get("rows", []), 1):
                source = row.get("source", {})
                operands = source.get("operands")
                if operands:
                    for op_index, operand in enumerate(operands, 1):
                        validate_operand(operand, "panels.%s.%s.row%d.operand%d" % (panel.get("panel_id"), series.get("name"), row_index, op_index), panel_declares_group=bool(panel.get("series_column") or panel.get("group_by")))
                else:
                    validate_operand(source, "panels.%s.%s.row%d" % (panel.get("panel_id"), series.get("name"), row_index), normalized=row, series_name=series.get("name"), panel_declares_group=bool(panel.get("series_column") or panel.get("group_by")))
                _validate_derived_row(row, "panels.%s.%s.row%d" % (panel.get("panel_id"), series.get("name"), row_index), issues)
                if not operands and not source.get("transformation") and as_float(row.get("y")) is not None and not _same_raw(row.get("y"), source.get("raw_value")):
                    issues.append({"field": "panels.%s.%s.row%d.y" % (panel.get("panel_id"), series.get("name"), row_index), "reason": "normalized y differs from source raw_value without a declared transformation", "blocking": True})
    return issues, evidence


def compile_spec(raw_spec, case_id, tables, confirmed=False, manifest=None):
    issues = []
    if raw_spec.get("case_id") not in (None, "", case_id):
        issues.append({"field": "case_id", "reason": "reviewed specification case_id does not match the current input case", "blocking": True})
    spec = prepare_spec(raw_spec, case_id, confirmed=confirmed)
    if spec.get("edit") and not spec.get("panels"):
        return spec, issues, []
    if not spec.get("panels"):
        issues.append({"field": "panels", "reason": "at least one chart panel or an explicit SVG edit is required", "blocking": True})
        return spec, issues, []
    for panel in spec.get("panels", []):
        if panel.get("chart_type") not in {"bar", "line", "scatter", "box", "heatmap"}:
            issues.append({"field": "panels.%s.chart_type" % panel.get("panel_id"), "reason": "unsupported chart type: %s" % panel.get("chart_type"), "blocking": True})
        if panel.get("x_scale") not in {"linear", "log"} or panel.get("y_scale") not in {"linear", "log"}:
            issues.append({"field": "panels.%s.scale" % panel.get("panel_id"), "reason": "scale must be linear or log", "blocking": True})
        if panel.get("chart_type") == "bar" and panel.get("y_scale") == "log":
            issues.append({"field": "panels.%s.y_scale" % panel.get("panel_id"), "reason": "log-scale bars require an explicit positive baseline model and are not inferred", "blocking": True})
        if panel.get("x_scale") == "log" and panel.get("chart_type") not in {"line", "scatter"}:
            issues.append({"field": "panels.%s.x_scale" % panel.get("panel_id"), "reason": "log x scale is supported only for numeric line/scatter coordinates", "blocking": True})
        if panel.get("chart_type") == "heatmap" and panel.get("y_scale") == "log":
            issues.append({"field": "panels.%s.y_scale" % panel.get("panel_id"), "reason": "log heatmap color mapping requires an explicit shared color model and is not inferred", "blocking": True})
        if not panel.get("series"):
            issues.append({"field": "panels.%s.series" % panel.get("panel_id"), "reason": "panel contains no series", "blocking": True})
    if raw_spec.get("compilation_status") != "compiled":
        _apply_transforms(spec, issues)
    spec["compilation_status"] = "compiled"
    for panel in spec.get("panels", []):
        for series in panel.get("series", []):
            seen = set()
            for row in series.get("rows", []):
                key = quote_cell(row.get("x"))
                if panel.get("chart_type") in {"bar", "heatmap"} and key in seen:
                    issues.append({"field": "panels.%s.%s.rows" % (panel.get("panel_id"), series.get("name")), "reason": "duplicate x/category coordinate would occlude a mark; aggregate explicitly or correct source selection", "blocking": True})
                seen.add(key)
                value, error = as_float(row.get("y")), as_float(row.get("err"))
                if panel.get("y_scale") == "log" and (value is not None and value <= 0 or error is not None and value is not None and value - error <= 0):
                    issues.append({"field": "panels.%s.%s.rows" % (panel.get("panel_id"), series.get("name")), "reason": "log y scale requires positive values and positive lower error bounds", "blocking": True})
                if panel.get("x_scale") == "log" and (as_float(row.get("x")) is None or as_float(row.get("x")) <= 0):
                    issues.append({"field": "panels.%s.%s.rows" % (panel.get("panel_id"), series.get("name")), "reason": "log x scale requires numeric positive coordinates", "blocking": True})
    source_issues, evidence = validate_sources(spec, tables, manifest=manifest)
    issues.extend(source_issues)
    return spec, issues, evidence
