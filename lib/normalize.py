import json
import math
import re
import shutil
import statistics
import subprocess
from collections import OrderedDict
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .util import as_float, percentile_linear, quote_cell

CHART_ALIASES = {
    "柱状图": "bar", "柱形图": "bar", "条形图": "bar", "bar": "bar", "column": "bar",
    "折线图": "line", "line": "line", "散点图": "scatter", "scatter": "scatter",
    "箱线图": "box", "箱形图": "box", "box": "box", "boxplot": "box",
    "热图": "heatmap", "heatmap": "heatmap", "heat map": "heatmap"
}
# Keys are normalized by _error_name before lookup.  Long tokens are matched
# before short tokens so, for example, standard_deviation is not read as SD_A.
ERROR_NAMES = {
    "sd": "SD", "std": "SD", "standard_deviation": "SD", "standard_dev": "SD",
    "sem": "SEM", "se": "SEM", "standard_error": "SEM",
    "standard_error_of_mean": "SEM", "standard_error_of_the_mean": "SEM",
    "ci95": "CI95", "ci_95": "CI95", "95_ci": "CI95", "95_percent_ci": "CI95",
    "ci90": "CI90", "ci_90": "CI90", "90_ci": "CI90", "90_percent_ci": "CI90",
    "ci99": "CI99", "ci_99": "CI99", "99_ci": "CI99", "99_percent_ci": "CI99"
}
ERROR_COLUMN_NAMES = set(ERROR_NAMES) | {"error", "err", "error_bar", "errorbar"}
_ERROR_TOKEN_NAMES = dict(ERROR_NAMES)
_ERROR_TOKEN_NAMES.update({"error": None, "err": None, "error_bar": None, "errorbar": None})
SUPPORTED_BOX_METHOD = "Tukey 1.5*IQR whiskers; linear (R type 7) quartiles"
_DERIVED_OPERATIONS = {"affine", "mean", "median", "boxplot", "non_numeric_label_edit"}
_SUMMARY_LINKED_FIELDS = (
    "error_column", "error_raw", "n_column", "n_raw",
    "significance_column", "significance_raw", "error_sharing"
)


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
    """Compatibility normalization used for explicit column requests."""
    text = str(value or "").strip().lower()
    text = re.sub(r"\([^)]*\)|\[[^]]*]", "", text)
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", text).strip("_")


def _error_name(value):
    """Normalize an error header without discarding parenthesized semantics."""
    text = str(value or "").strip().lower()
    text = text.replace("％", "%")
    text = re.sub(r"[\(\)\[\]{}]+", "_", text)
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", text).strip("_")


def _exact_column(columns, requested):
    if requested in columns:
        return requested
    if requested is not None:
        matches = [column for column in columns if _clean_name(column) == _clean_name(requested)]
        return matches[0] if len(matches) == 1 else None
    return None


def _identity_key(value):
    """A typed, structured key; display strings are never used as identity."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _numeric_counts(table):
    counts = {}
    for column in table["columns"]:
        present = [row["values"].get(column) for row in table["rows"] if row["values"].get(column) not in (None, "")]
        numeric = [as_float(value) for value in present]
        counts[column] = sum(value is not None for value in numeric)
    return counts


def _matching_tables(tables, requested):
    exact = [table for table in tables if table["name"] == requested]
    if exact:
        return exact
    return [table for table in tables if table["name"].endswith("#" + str(requested))]


def _table_choice(config, tables, issues, notes=None):
    requested = config.get("table") or config.get("table_name") or config.get("source_table")
    if requested:
        matches = _matching_tables(tables, requested)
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
    unique_requested_columns = list(dict.fromkeys(requested_columns))
    for table in tables:
        counts = _numeric_counts(table)
        score = sum(1 for count in counts.values() if count)
        if score and table["rows"]:
            matched = sum(1 for column in unique_requested_columns if _exact_column(table["columns"], column))
            embedded_priority = 1 if table.get("embedded") else 0
            ranked.append((matched, embedded_priority, score, len(table["rows"]), table))
    if not ranked:
        issues.append({"field": "source_data", "reason": "no table with numeric values was found in supplied materials"})
        return None
    if requested_columns:
        unique_requested = set(unique_requested_columns)
        full_matches = [item for item in ranked if item[0] == len(unique_requested)]
        if len(full_matches) > 1:
            # A draft is useful for review, but it is not source_direct truth.
            chosen = sorted(full_matches, key=lambda item: (item[4]["name"], item[4].get("file", "")))[0]
            names = sorted(item[4]["name"] for item in full_matches)
            issues.append({
                "field": "table", "reason": "multiple tables fully match the requested columns; deterministic draft selected %s; explicit table selection is required" % chosen[4]["name"],
                "candidates": names, "selected": chosen[4]["name"], "blocking": False,
                "review_required": True, "note": "review_required"
            })
            if notes is not None:
                notes.append("review_required: multiple tables fully match; %s is a deterministic draft, not confirmed table selection." % chosen[4]["name"])
            return chosen[4]
        if len(full_matches) == 1:
            return full_matches[0][4]
        best_match = max(item[0] for item in ranked)
        finalists = [item for item in ranked if item[0] == best_match]
        if best_match == 0:
            issues.append({"field": "source_data", "reason": "none of the candidate tables contains the explicitly requested columns"})
            return None
        if len(finalists) > 1:
            issues.append({"field": "source_data", "reason": "multiple candidate tables match only part of the requested column set; specify table explicitly"})
            return None
        ranked = finalists
    ranked.sort(key=lambda item: (item[0], item[1], item[2], item[3], item[4]["name"]), reverse=True)
    return ranked[0][4]


def _task_error_type(task_text):
    text = (task_text or "").lower()
    patterns = (
        (r"\bstandard\s+error(?:\s+of\s+(?:the\s+)?mean)?\b|\bs\s*\.?\s*e\s*\.?\s*m\s*\.?\b", "SEM"),
        (r"\bstandard\s+deviation\b|\bs\s*\.?\s*d\s*\.?\b", "SD"),
        (r"\b95\s*%\s*(?:confidence\s+interval|ci)\b|\bci\s*[-_ ]?95\b", "CI95"),
        (r"\b90\s*%\s*(?:confidence\s+interval|ci)\b|\bci\s*[-_ ]?90\b", "CI90"),
        (r"\b99\s*%\s*(?:confidence\s+interval|ci)\b|\bci\s*[-_ ]?99\b", "CI99")
    )
    for pattern, error_type in patterns:
        if re.search(pattern, text):
            return error_type
    return None


def _error_type(value):
    if value in (None, ""):
        return None
    cleaned = _error_name(value)
    if cleaned == "none":
        return "NONE"
    return ERROR_NAMES.get(cleaned, str(value).strip().upper())


def _error_header(column):
    """Return (meaning, measurement-key, is_generic) for an error-like header."""
    cleaned = _error_name(column)
    if cleaned in _ERROR_TOKEN_NAMES:
        return _ERROR_TOKEN_NAMES[cleaned], None, True
    for token in sorted(_ERROR_TOKEN_NAMES, key=len, reverse=True):
        base = None
        if cleaned.endswith("_" + token):
            base = cleaned[:-(len(token) + 1)]
        elif cleaned.startswith(token + "_"):
            base = cleaned[len(token) + 1:]
        if base:
            return _ERROR_TOKEN_NAMES[token], base, False
    return None, None, False


def _paired_error_owner(columns, candidate):
    meaning, base, generic = _error_header(candidate)
    if generic or not base:
        return None
    matches = [column for column in columns if column != candidate and _error_name(column) == base]
    return matches[0] if len(matches) == 1 else None


def _column_error_type(column):
    return _error_header(column)[0] if column else None


def _resolve_error_columns(columns, y_columns, requested, issues, notes):
    """Resolve measurement-specific errors without ambiguous implicit sharing."""
    assignments = {column: {"column": None, "type": None, "mode": None} for column in y_columns}
    explicit = requested not in (None, "")
    if explicit:
        resolved = _exact_column(columns, requested)
        if not resolved:
            issues.append({"field": "error_column", "reason": "explicitly requested error column not found: %s; no fallback error column was selected" % requested, "blocking": True})
            return assignments
        meaning, measurement, generic = _error_header(resolved)
        if len(y_columns) > 1 and not generic:
            issues.append({"field": "error_column", "reason": "explicitly requested error column %s is paired to one measurement and cannot be shared by multiple y columns" % resolved, "blocking": True})
            for y_column in y_columns:
                if _error_name(y_column) == measurement:
                    assignments[y_column] = {"column": resolved, "type": meaning, "mode": "explicit"}
            return assignments
        mode = "explicit_shared" if len(y_columns) > 1 else "explicit"
        for y_column in y_columns:
            assignments[y_column] = {"column": resolved, "type": meaning, "mode": mode}
        if mode == "explicit_shared":
            notes.append("Error column %s is explicitly shared by multiple measurements (explicit_shared)." % resolved)
        return assignments

    generic_candidates = [column for column in columns if _error_header(column)[2]]
    for y_column in y_columns:
        paired = [column for column in columns if _paired_error_owner(columns, column) == y_column]
        if len(paired) == 1:
            selected = paired[0]
            assignments[y_column] = {"column": selected, "type": _column_error_type(selected), "mode": "inferred_paired"}
        elif len(paired) > 1:
            issues.append({"field": "error_column", "reason": "multiple paired error columns match %s; error left unassigned for review" % y_column, "candidates": sorted(paired), "blocking": False, "review_required": True})

    unresolved = [column for column in y_columns if not assignments[column]["column"]]
    if len(generic_candidates) == 1 and unresolved:
        generic = generic_candidates[0]
        if len(y_columns) == 1:
            assignments[unresolved[0]] = {"column": generic, "type": _column_error_type(generic), "mode": "inferred_generic"}
        else:
            issues.append({
                "field": "error_column", "reason": "inferred generic error column %s cannot be reused silently for multiple measurements; ambiguous error left unassigned" % generic,
                "column": generic, "measurements": unresolved, "blocking": False,
                "review_required": True, "note": "review_required"
            })
            notes.append("review_required: generic error column %s was not assigned to multiple measurements; specify error_column explicitly for explicit_shared use." % generic)
    elif len(generic_candidates) > 1 and unresolved:
        issues.append({"field": "error_column", "reason": "multiple generic error columns are ambiguous; no inferred generic error was assigned", "candidates": sorted(generic_candidates), "blocking": False, "review_required": True})
    for y_column, assignment in assignments.items():
        if assignment["column"] and assignment["type"] is None:
            issues.append({"field": "error_type", "reason": "error column %s has unknown meaning; series error_type left unspecified for review" % assignment["column"], "blocking": False, "review_required": True})
    return assignments


def _n_column(columns, requested=None, issues=None):
    if requested not in (None, ""):
        explicit = _exact_column(columns, requested)
        if not explicit and issues is not None:
            issues.append({"field": "n_column", "reason": "explicitly requested n column not found: %s; no fallback n column was selected" % requested, "blocking": True})
        return explicit
    return next((column for column in columns if _clean_name(column) in {"n", "sample_size", "samplesize", "replicates"}), None)


def _significance_column(columns, requested=None, issues=None):
    if requested not in (None, ""):
        explicit = _exact_column(columns, requested)
        if not explicit and issues is not None:
            issues.append({"field": "significance_column", "reason": "explicitly requested significance column not found: %s; no fallback significance column was selected" % requested, "blocking": True})
        return explicit
    return next((column for column in columns if _clean_name(column) in {"significance", "sig", "stars", "significance_mark"}), None)


_MAX_SAMPLE_SIZE = (1 << 63) - 1


def _parse_n(value):
    """Parse an exact, positive signed-64-bit integer without fractional truncation."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if 0 < value <= _MAX_SAMPLE_SIZE else None
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() and 0 < value <= _MAX_SAMPLE_SIZE else None
    if isinstance(value, str):
        text = value.strip()
        if len(text) > 128 or not re.fullmatch(r"[+-]?(?:(?:\d+(?:\.\d*)?)|(?:\.\d+))(?:[eE][+-]?\d+)?", text):
            return None
        try:
            parsed = Decimal(text)
            if parsed.is_finite() and parsed == parsed.to_integral_value() and 0 < parsed <= _MAX_SAMPLE_SIZE:
                return int(parsed)
        except (InvalidOperation, ValueError, OverflowError, MemoryError):
            return None
    return None


def _row_source(table, row, y_column, x_column=None, error_column=None, n_column=None, significance_column=None, error_mode=None):
    values = row["values"]
    source = {
        "table": table["name"], "file": table["file"], "column": y_column,
        "row": int(row["row"]), "raw_value": values.get(y_column), "quote": row.get("quote", "")
    }
    if x_column:
        source.update({"x_column": x_column, "x_raw": values.get(x_column)})
    if error_column:
        source.update({"error_column": error_column, "error_raw": values.get(error_column)})
        if error_mode:
            source["error_sharing"] = error_mode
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
    panel["values_required"] = "show_values" in config and bool(config.get("show_values"))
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

    table = _table_choice(config, tables, issues, notes)
    if table is None:
        return {"case_id": case_id, "panels": [], "review_status": "blocked"}, issues, notes
    columns = table["columns"]
    counts = _numeric_counts(table)
    numeric_columns = [column for column in columns if counts[column]]
    categorical_columns = [column for column in columns if not counts[column] and any(row["values"].get(column) not in (None, "") for row in table["rows"])]
    requested_type = _chart_type(config.get("chart_type") or config.get("type")) or _task_chart_type(task_text)
    table_review = any(issue.get("field") == "table" and issue.get("review_required") for issue in issues)
    review = "inferred_requires_confirmation" if table_review or not requested_type else "source_direct"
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
    n_col_guess = _n_column(columns, config.get("n_column"), issues)
    sig_col_guess = _significance_column(columns, config.get("significance_column"), issues)
    if n_col_guess:
        excluded.add(n_col_guess)
    if sig_col_guess:
        excluded.add(sig_col_guess)
    error_like = {column for column in columns if _error_header(column)[2] or _paired_error_owner(columns, column)}
    if chart_type == "heatmap" and _error_type(config.get("error_type")) != "NONE" and config.get("error_column") not in (None, "") and not _exact_column(columns, config.get("error_column")):
        issues.append({"field": "error_column", "reason": "explicitly requested error column not found: %s; no fallback error column was selected" % config.get("error_column"), "blocking": True})
    if chart_type == "heatmap":
        category_candidates = [column for column in categorical_columns if column not in excluded]
        x_column = x_column or (category_candidates[0] if category_candidates else None)
        color_requested = config.get("color_column") or config.get("column_column")
        color_column = _exact_column(columns, color_requested)
        if color_requested and not color_column:
            issues.append({"field": "color_column", "reason": "requested heatmap grouping column not found: %s" % color_requested})
        color_column = color_column or next((column for column in category_candidates if column != x_column), None)
        value_column = _exact_column(columns, config.get("y_column") or config.get("value_column")) or next((column for column in numeric_columns if column not in excluded and column not in error_like), None)
        if not x_column or not color_column or not value_column:
            issues.append({"field": "heatmap_mapping", "reason": "heatmap requires two categorical columns and one numeric value column; use an explicit spec"})
            return {"case_id": case_id, "panels": [], "review_status": "blocked"}, issues, notes
        rows_by_group = OrderedDict()
        for row in table["rows"]:
            group_raw = row["values"].get(color_column)
            y = as_float(row["values"].get(value_column))
            if y is None or not math.isfinite(y):
                report_omitted(table, row, value_column)
                continue
            identity = {"series_column": color_column, "series_raw": group_raw, "value_column": value_column, "multi_measurement": False}
            key = _identity_key(identity)
            source = dict(_row_source(table, row, value_column, x_column), series_column=color_column, series_raw=group_raw)
            rows_by_group.setdefault(key, {"name": quote_cell(group_raw), "identity": identity, "rows": []})["rows"].append({"x": row["values"].get(x_column), "y": y, "source": source})
        series = [{"name": item["name"], "group_identity": item["identity"], "rows": item["rows"]} for item in rows_by_group.values()]
        panel = _base_panel(config, chart_type, case_id)
        panel.update({"x_label": panel["x_label"] or x_column, "y_label": panel["y_label"] or color_column, "series": series, "series_column": color_column, "color_label": value_column})
        return {"case_id": case_id, "title": config.get("title", ""), "caption": config.get("caption", ""), "panels": [panel], "style": config.get("style", {}), "review_status": review, "inference": {"assumptions": notes, "table": table["name"]}}, issues, notes

    excluded.update(error_like)
    if not x_column:
        if chart_type == "scatter":
            x_column = _exact_column(columns, config.get("x_column")) or next((column for column in numeric_columns if column not in excluded), None)
        else:
            x_column = next((column for column in categorical_columns if column not in excluded), None)
            if x_column is None:
                x_column = next((column for column in numeric_columns if column not in excluded), None)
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
            y_columns = [column for column in numeric_columns if column not in excluded]
    if not y_columns:
        issues.append({"field": "y_columns", "reason": "no usable numeric y column could be identified"})
        return {"case_id": case_id, "panels": [], "review_status": "blocked"}, issues, notes

    requested_error_type = _error_type(config.get("error_type"))
    if requested_error_type == "NONE":
        error_assignments = {column: {"column": None, "type": None, "mode": None} for column in y_columns}
    else:
        error_assignments = _resolve_error_columns(columns, y_columns, config.get("error_column"), issues, notes)
    task_error_type = _task_error_type(task_text)
    numeric_x_required = chart_type == "scatter" or (chart_type == "line" and x_column in numeric_columns)
    grouped = OrderedDict()
    for y_column in y_columns:
        assignment = error_assignments[y_column]
        error_col = assignment["column"]
        n_col = n_col_guess
        sig_col = sig_col_guess
        for row in table["rows"]:
            x_value = as_float(row["values"].get(x_column))
            if numeric_x_required and (x_value is None or not math.isfinite(x_value)):
                report_omitted(table, row, x_column, "selected numeric x")
                continue
            y = as_float(row["values"].get(y_column))
            if y is None or not math.isfinite(y):
                report_omitted(table, row, y_column)
                continue
            if group_column:
                group_raw = row["values"].get(group_column)
                name = "%s | %s" % (quote_cell(group_raw), y_column) if len(y_columns) > 1 else quote_cell(group_raw)
                identity = {"series_column": group_column, "series_raw": group_raw, "value_column": y_column, "multi_measurement": len(y_columns) > 1}
            else:
                group_raw = None
                name = y_column
                identity = None
            key = (_identity_key(identity) if identity is not None else _identity_key({"value_column": y_column}), error_col, n_col, sig_col)
            bucket = grouped.setdefault(key, {"name": name, "identity": identity, "rows": [], "assignment": assignment})
            source = _row_source(table, row, y_column, x_column, error_col, n_col, sig_col, assignment["mode"])
            if group_column:
                source.update({"series_column": group_column, "series_raw": group_raw})
            item = {"x": row["values"].get(x_column), "y": y, "source": source}
            if error_col or group_column:
                item["err"] = as_float(row["values"].get(error_col)) if error_col else None
            if n_col or group_column:
                item["n"] = None
            if n_col:
                raw_n = row["values"].get(n_col)
                parsed_n = _parse_n(raw_n)
                item["n"] = parsed_n
                if raw_n not in (None, "") and parsed_n is None:
                    issues.append({"field": "source_data.%s.row%s.%s" % (table["name"], row["row"], n_col), "reason": "sample size must be a strictly positive integer; no truncation or boolean coercion was applied", "raw_value": raw_n, "blocking": False})
            if sig_col and row["values"].get(sig_col) is not None:
                item["significance"] = quote_cell(row["values"].get(sig_col))
            elif group_column:
                item["significance"] = None
            bucket["rows"].append(item)
    series = []
    for bucket in grouped.values():
        assignment = bucket["assignment"]
        entry = {"name": bucket["name"], "rows": bucket["rows"]}
        if bucket["identity"] is not None:
            entry["group_identity"] = bucket["identity"]
        series_type = requested_error_type or assignment["type"] or task_error_type
        if series_type and series_type != "NONE":
            entry["error_type"] = series_type
        if assignment["mode"]:
            entry["error_sharing"] = assignment["mode"]
        series.append(entry)
    known_types = {entry.get("error_type") for entry in series if entry.get("error_type")}
    panel_error_type = requested_error_type
    if not panel_error_type and len(known_types) == 1 and all(entry.get("error_type") in known_types for entry in series):
        panel_error_type = next(iter(known_types))
    if not panel_error_type and not known_types:
        panel_error_type = task_error_type
    panel = _base_panel(config, chart_type, case_id)
    panel.update({
        "x_label": panel["x_label"] or x_column,
        "y_label": panel["y_label"] or (y_columns[0] if len(y_columns) == 1 else "Value"),
        "series": series, "series_column": group_column, "error_type": panel_error_type, "aggregate": config.get("aggregate"),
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
        if "values_required" not in panel:
            panel["values_required"] = bool(panel.get("show_values")) and raw_spec.get("compilation_status") != "compiled"
        panel.setdefault("show_values", panel["chart_type"] == "bar")
        for s_index, series in enumerate(panel["series"], 1):
            series.setdefault("name", "series_%d" % s_index)
            series.setdefault("series_id", "s%d" % s_index)
            suppress_errors = _error_type(series.get("error_type") or panel.get("error_type")) == "NONE"
            for row in series.get("rows", []):
                row.setdefault("source", {})
                source = row["source"]
                derived = isinstance(source, dict) and (bool(source.get("operands")) or (source.get("transformation") or {}).get("operation") in {"mean", "median", "boxplot"})
                if suppress_errors and not derived and isinstance(source, dict):
                    row["err"] = None
                    if source.get("error_column"):
                        suppressed = {"column": source.get("error_column"),
                                      "reason": "error_type=NONE; source cell retained as suppressed evidence, not plotted"}
                        if "error_raw" in source:
                            suppressed["raw_value"] = source["error_raw"]
                        source["suppressed_error"] = suppressed
                    for key in ("error_column", "error_raw", "error_sharing"):
                        source.pop(key, None)
    return spec


def _append_transformation(source, transformation):
    result = dict(source or {})
    chain = list(result.get("transformation_chain") or [])
    current = result.get("transformation")
    if current and (not chain or chain[-1] != current):
        chain.append(current)
    if not chain or chain[-1] != transformation:
        chain.append(transformation)
    result["transformation"] = transformation
    result["transformation_chain"] = chain
    return result


def _affine_unit_declaration(transform):
    """Canonicalize optional unit metadata without using it as a numeric operand."""
    if not isinstance(transform, dict):
        return {}
    declaration = {}
    input_unit = transform.get("input_unit", transform.get("source_unit"))
    output_unit = transform.get("output_unit", transform.get("target_unit"))
    if input_unit not in (None, ""):
        declaration["input_unit"] = str(input_unit)
    if output_unit not in (None, ""):
        declaration["output_unit"] = str(output_unit)
    return declaration


def _summary_source(base_source, valid, operation, excluded=None):
    source = dict(base_source or {})
    for key in _SUMMARY_LINKED_FIELDS:
        source.pop(key, None)
    source["raw_value"] = [row.get("source", {}).get("raw_value") for row, _ in valid]
    source["operands"] = [row.get("source", {}) for row, _ in valid]
    if excluded:
        source["excluded_operands"] = excluded
    else:
        source.pop("excluded_operands", None)
    return source


def _exclusion_record(row, quantity):
    return {"source": row.get("source", {}), "raw_value": row.get("y"), "reason": "%s excluded because y is missing, non-numeric, or non-finite" % quantity}


def _aggregate_rows(panel, issues):
    aggregation = panel.get("aggregate")
    if aggregation is None:
        return
    if not isinstance(aggregation, dict):
        issues.append({"field": "panels.%s.aggregate" % panel.get("panel_id"), "reason": "aggregate declaration must be an object", "blocking": True})
        return
    statistic = str(aggregation.get("statistic", "mean")).lower()
    if statistic not in {"mean", "median"}:
        issues.append({"field": "panels.%s.aggregate.statistic" % panel.get("panel_id"), "reason": "unsupported aggregate statistic: %s" % statistic, "blocking": True})
        return
    applied_types = []
    for series in panel.get("series", []):
        derived_rows = [row for row in series.get("rows", []) if isinstance(row.get("source"), dict) and (row["source"].get("transformation") or {}).get("operation") in {"mean", "median"} and "operands" in row["source"]]
        if derived_rows:
            if len(derived_rows) != len(series.get("rows", [])):
                issues.append({"field": "panels.%s.%s.aggregate" % (panel.get("panel_id"), series.get("name")), "reason": "cannot mix derived aggregate rows and raw replicates in one aggregation pass", "blocking": True})
                continue
            for row in derived_rows:
                applied_types.append(_error_type((row["source"].get("transformation") or {}).get("error")))
            continue
        error_request = aggregation.get("error_type") if "error_type" in aggregation else (series.get("error_type") or panel.get("error_type"))
        error_type = _error_type(error_request)
        if error_type == "NONE":
            error_type = None
        if error_request and error_type not in {"SD", "SEM"}:
            issues.append({"field": "panels.%s.%s.aggregate.error_type" % (panel.get("panel_id"), series.get("name")), "reason": "aggregate error type %s is not supported without supplied interval bounds; use raw/source-provided CI bounds instead" % error_type, "blocking": True})
            continue
        applied_types.append(error_type)
        groups = OrderedDict()
        for row in series.get("rows", []):
            groups.setdefault(_identity_key(row.get("x")), []).append(row)
        compiled = []
        for group_rows in groups.values():
            numeric = [(row, as_float(row.get("y"))) for row in group_rows]
            excluded = []
            for row, value in numeric:
                if value is None or not math.isfinite(value):
                    source = row.get("source", {})
                    excluded.append(_exclusion_record(row, "aggregate replicate"))
                    issues.append({"field": "panels.%s.%s.aggregate" % (panel.get("panel_id"), series.get("name")), "reason": "replicate excluded from aggregate because y is missing, non-numeric, or non-finite", "table": source.get("table"), "file": source.get("file"), "column": source.get("column"), "row": source.get("row"), "raw_value": row.get("y"), "blocking": False})
            valid = [(row, value) for row, value in numeric if value is not None and math.isfinite(value)]
            if not valid:
                continue
            values = [value for _, value in valid]
            try:
                center = statistics.mean(values) if statistic == "mean" else statistics.median(values)
            except (ArithmeticError, ValueError) as exc:
                issues.append({"field": "panels.%s.%s.aggregate.statistic" % (panel.get("panel_id"), series.get("name")), "reason": "aggregate center could not be computed: %s" % exc, "blocking": True})
                continue
            if not math.isfinite(center):
                issues.append({"field": "panels.%s.%s.aggregate.statistic" % (panel.get("panel_id"), series.get("name")), "reason": "aggregate center must be finite", "blocking": True})
                continue
            n = len(values)
            err = None
            if error_type in {"SD", "SEM"} and n < 2:
                issues.append({"field": "panels.%s.%s.aggregate" % (panel.get("panel_id"), series.get("name")), "reason": "sample SD/SEM is undefined for n=1 at %s; no zero error bar was invented" % group_rows[0].get("x"), "blocking": True})
                continue
            if error_type in {"SD", "SEM"}:
                try:
                    sd = statistics.stdev(values)
                    err = sd if error_type == "SD" else sd / math.sqrt(n)
                except (ArithmeticError, ValueError) as exc:
                    issues.append({"field": "panels.%s.%s.aggregate.error_type" % (panel.get("panel_id"), series.get("name")), "reason": "aggregate error could not be computed: %s" % exc, "blocking": True})
                    continue
                if not math.isfinite(err):
                    issues.append({"field": "panels.%s.%s.aggregate.error_type" % (panel.get("panel_id"), series.get("name")), "reason": "aggregate SD/SEM must be finite", "blocking": True})
                    continue
            base = dict(valid[0][0])
            base.pop("significance", None)
            base.pop("box", None)
            source = _summary_source(base.get("source", {}), valid, statistic, excluded)
            base.update({
                "x": valid[0][0].get("x"), "y": center, "err": err, "n": n,
                "source": _append_transformation(source, {"operation": statistic, "operand_count": n, "missing_excluded": len(excluded), "error": error_type})
            })
            compiled.append(base)
        series["rows"] = compiled
        if error_type:
            series["error_type"] = error_type
        else:
            series.pop("error_type", None)
    unique_types = {_error_type(value) for value in applied_types}
    panel["aggregation_applied"] = {"statistic": statistic, "error_type": next(iter(unique_types)) if len(unique_types) == 1 else None}


def _box_rows(panel, issues):
    if panel.get("chart_type") != "box":
        return
    method = panel.get("box_method") or SUPPORTED_BOX_METHOD
    if method != SUPPORTED_BOX_METHOD:
        issues.append({"field": "panels.%s.box_method" % panel.get("panel_id"), "reason": "unsupported box method; supported method is %s" % SUPPORTED_BOX_METHOD, "blocking": True})
        return
    for series in panel.get("series", []):
        derived_rows = [row for row in series.get("rows", []) if isinstance(row.get("source"), dict) and (row["source"].get("transformation") or {}).get("operation") == "boxplot" and "operands" in row["source"]]
        if derived_rows:
            if len(derived_rows) != len(series.get("rows", [])):
                issues.append({"field": "panels.%s.%s.box" % (panel.get("panel_id"), series.get("name")), "reason": "cannot mix derived box rows and raw replicates in one compilation pass", "blocking": True})
            continue
        groups = OrderedDict()
        for row in series.get("rows", []):
            groups.setdefault(_identity_key(row.get("x")), []).append(row)
        compiled = []
        for group_rows in groups.values():
            box_operands = [(row, as_float(row.get("y"))) for row in group_rows]
            excluded = []
            for row, value in box_operands:
                if value is None or not math.isfinite(value):
                    source = row.get("source", {})
                    excluded.append(_exclusion_record(row, "box replicate"))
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
            base.pop("significance", None)
            source = _summary_source(base.get("source", {}), valid, "boxplot", excluded)
            base.update({
                "x": valid[0][0].get("x"), "y": median, "err": None, "n": len(values),
                "box": {"q1": q1, "median": median, "q3": q3, "whisker_low": low, "whisker_high": high, "outliers": outliers},
                "source": _append_transformation(source, {"operation": "boxplot", "method": method, "operand_count": len(values), "n": len(values), "missing_excluded": len(excluded)})
            })
            compiled.append(base)
        series["rows"] = compiled
    panel["box_method"] = method


def _apply_transforms(spec, issues):
    for panel in spec.get("panels", []):
        for series in panel.get("series", []):
            transform = series.get("transform") or panel.get("transform")
            if transform:
                label = "panels.%s.%s.transform" % (panel.get("panel_id"), series.get("name"))
                if not isinstance(transform, dict):
                    issues.append({"field": label, "reason": "affine transform must be an object", "blocking": True})
                    continue
                operation = transform.get("operation", "affine")
                if operation != "affine":
                    issues.append({"field": label + ".operation", "reason": "unknown transformation operation: %s" % operation, "blocking": True})
                    continue
                factor = as_float(transform.get("scale", 1.0))
                offset = as_float(transform.get("offset", 0.0))
                valid = True
                if factor is None or factor == 0:
                    issues.append({"field": label + ".scale", "reason": "affine scale must be a finite nonzero number", "raw_value": transform.get("scale", 1.0), "blocking": True})
                    valid = False
                if offset is None:
                    issues.append({"field": label + ".offset", "reason": "affine offset must be a finite number", "raw_value": transform.get("offset", 0.0), "blocking": True})
                    valid = False
                if not valid:
                    continue
                for row in series.get("rows", []):
                    original = as_float(row.get("y"))
                    if original is None:
                        continue
                    original_error = as_float(row.get("err"))
                    try:
                        transformed = original * factor + offset
                        transformed_error = original_error * abs(factor) if original_error is not None else None
                    except (OverflowError, ValueError, TypeError):
                        transformed = None
                        transformed_error = None
                    if transformed is None or not math.isfinite(transformed) or transformed_error is not None and not math.isfinite(transformed_error):
                        issues.append({"field": label + ".scale", "reason": "affine parameters produce a non-finite value or error magnitude", "blocking": True})
                        continue
                    row["y"] = transformed
                    if transformed_error is not None:
                        row["err"] = transformed_error
                    affine_record = {"operation": "affine", "scale": factor, "offset": offset, "untransformed_value": original, "untransformed_error": original_error}
                    affine_record.update(_affine_unit_declaration(transform))
                    row["source"] = _append_transformation(row.get("source", {}), affine_record)
        _aggregate_rows(panel, issues)
        _box_rows(panel, issues)


def _same_raw(left, right):
    if quote_cell(left) == quote_cell(right):
        return True
    lnum, rnum = as_float(left), as_float(right)
    return lnum is not None and rnum is not None and lnum == rnum


def _close_number(left, right):
    left, right = as_float(left), as_float(right)
    return left is not None and right is not None and math.isfinite(left) and math.isfinite(right) and math.isclose(left, right, rel_tol=1e-10, abs_tol=1e-12)


def _apply_affine_chain(source, raw_value, error_magnitude=False):
    current = as_float(raw_value)
    if current is None or not math.isfinite(current):
        raise ValueError("a finite numeric operand is required")
    transformation = source.get("transformation") or {}
    chain = source.get("transformation_chain") or ([transformation] if transformation else [])
    if not isinstance(chain, list):
        raise ValueError("transformation_chain must be an array")
    for step in chain:
        if not isinstance(step, dict):
            raise ValueError("transformation steps must be objects")
        if step.get("operation") != "affine":
            raise ValueError("unsupported derived operation: %s" % step.get("operation"))
        factor, offset = as_float(step.get("scale", 1.0)), as_float(step.get("offset", 0.0))
        if factor is None or factor == 0:
            raise ValueError("affine scale must be finite and nonzero")
        if offset is None:
            raise ValueError("affine offset must be finite")
        current = current * abs(factor) if error_magnitude else current * factor + offset
        if not math.isfinite(current):
            raise ValueError("affine result must be finite")
    return current


def _same_source_locator(left, right):
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    for key in ("table", "column", "row"):
        if quote_cell(left.get(key)) != quote_cell(right.get(key)):
            return False
    if left.get("file") is not None and right.get("file") is not None and left.get("file") != right.get("file"):
        return False
    return "raw_value" in left and "raw_value" in right and _same_raw(left.get("raw_value"), right.get("raw_value"))


def _validate_excluded(source, transformation, label, issues):
    excluded = source.get("excluded_operands", transformation.get("excluded_operands"))
    declared_count = transformation.get("missing_excluded", 0)
    if type(declared_count) is not int or declared_count < 0:
        issues.append({"field": label + ".missing_excluded", "reason": "missing_excluded must be a nonnegative integer", "blocking": True})
        return
    if excluded is None:
        if declared_count:
            issues.append({"field": label + ".missing_excluded", "reason": "%d non-finite operands were excluded according to the preserved compiled diagnostic" % declared_count, "blocking": False})
        return
    if not isinstance(excluded, list) or len(excluded) != declared_count:
        issues.append({"field": label + ".excluded_operands", "reason": "excluded operand diagnostics do not match missing_excluded", "blocking": True})
        return
    for index, item in enumerate(excluded, 1):
        issues.append({"field": label + ".excluded_operands[%d]" % index, "reason": (item.get("reason") if isinstance(item, dict) else None) or "non-finite operand excluded from derived statistics", "raw_value": item.get("raw_value") if isinstance(item, dict) else None, "blocking": False})


def _validate_derived_row(row, label, issues, numeric_chart=True):
    """Recompute every declared result, including when compilation_status is compiled."""
    source = row.get("source") if isinstance(row.get("source"), dict) else {}
    transformation = source.get("transformation") or {}
    if transformation and not isinstance(transformation, dict):
        issues.append({"field": label + ".transformation", "reason": "transformation must be an object", "blocking": True})
        return
    operation = transformation.get("operation")
    if operation == "non_numeric_label_edit" and not numeric_chart:
        return
    chain = source.get("transformation_chain") or ([transformation] if transformation else [])
    if not isinstance(chain, list) or any(not isinstance(step, dict) for step in chain):
        issues.append({"field": label + ".transformation_chain", "reason": "transformation chain must be an array of objects", "blocking": True})
        return
    for step in chain:
        step_operation = step.get("operation")
        if step_operation not in _DERIVED_OPERATIONS or (step_operation == "non_numeric_label_edit" and numeric_chart):
            issues.append({"field": label + ".transformation", "reason": "unknown or unsupported transformation operation: %s" % step_operation, "blocking": True})
            return
    operands_present = "operands" in source
    operands = source.get("operands")
    if operands_present and (not isinstance(operands, list) or not operands):
        issues.append({"field": label + ".operands", "reason": "derived operands must be a nonempty array; operands-only output cannot bypass transformation verification", "blocking": True})
        return
    if operands_present and operation not in {"mean", "median", "boxplot"}:
        issues.append({"field": label + ".transformation", "reason": "source operands require a declared mean, median, or boxplot operation; operands-only output is not accepted", "blocking": True})
        return
    if operation in {"mean", "median", "boxplot"} and not operands_present:
        issues.append({"field": label + ".operands", "reason": "%s output requires explicit raw source operands" % operation, "blocking": True})
        return
    if operation and operation not in _DERIVED_OPERATIONS:
        issues.append({"field": label + ".transformation", "reason": "unknown transformation operation: %s" % operation, "blocking": True})
        return
    if operation == "non_numeric_label_edit":
        issues.append({"field": label + ".transformation", "reason": "non_numeric_label_edit is internal to SVG text editing and is not numeric chart data", "blocking": True})
        return
    if chain and (not operation or chain[-1].get("operation") != operation):
        issues.append({"field": label + ".transformation_chain", "reason": "last transformation-chain step must equal the declared transformation", "blocking": True})
        return
    if not operands_present:
        if operation == "affine":
            try:
                expected = _apply_affine_chain(source, source.get("raw_value"))
            except (ValueError, TypeError, OverflowError) as exc:
                issues.append({"field": label + ".transformation", "reason": "affine verification failed: %s" % exc, "blocking": True})
                return
            if not _close_number(row.get("y"), expected):
                issues.append({"field": label + ".y", "reason": "plotted value differs from its declared affine transformation", "expected": expected, "actual": row.get("y"), "blocking": True})
        return

    values = []
    for index, operand in enumerate(operands, 1):
        if not isinstance(operand, dict):
            issues.append({"field": label + ".operands[%d]" % index, "reason": "derived operand source must be an object", "blocking": True})
            return
        try:
            values.append(_apply_affine_chain(operand, operand.get("raw_value")))
        except (ValueError, TypeError, OverflowError) as exc:
            issues.append({"field": label + ".operands[%d]" % index, "reason": "operand derivation could not be verified: %s" % exc, "blocking": True})
            return
    prefix = chain[:-1]
    if prefix:
        if any(step.get("operation") != "affine" for step in prefix):
            issues.append({"field": label + ".transformation_chain", "reason": "only affine steps may precede an aggregate/box summary", "blocking": True})
        prefix_signature = [(step.get("operation"), as_float(step.get("scale", 1.0)), as_float(step.get("offset", 0.0))) for step in prefix]
        for index, operand in enumerate(operands, 1):
            operand_transformation = operand.get("transformation") or {}
            operand_chain = operand.get("transformation_chain") or ([operand_transformation] if operand_transformation else [])
            operand_signature = [(step.get("operation"), as_float(step.get("scale", 1.0)), as_float(step.get("offset", 0.0))) for step in operand_chain]
            if operand_signature != prefix_signature:
                issues.append({"field": label + ".transformation_chain", "reason": "summary affine prefix does not match the verified chain of operand %d" % index, "blocking": True})
                break
    expected_raw = [operand.get("raw_value") for operand in operands]
    actual_raw = source.get("raw_value")
    if not isinstance(actual_raw, list) or len(actual_raw) != len(expected_raw) or any(not _same_raw(actual, expected) for actual, expected in zip(actual_raw, expected_raw)):
        issues.append({"field": label + ".raw_value", "reason": "derived raw_value array must exactly represent the declared source operands", "blocking": True})
    n = len(values)
    if type(row.get("n")) is not int or row.get("n") != n or type(transformation.get("operand_count")) is not int or transformation.get("operand_count") != n:
        issues.append({"field": label + ".n", "reason": "declared sample size/operand_count differs from the verified operand count", "expected": n, "blocking": True})
    _validate_excluded(source, transformation, label, issues)

    if operation in {"mean", "median"}:
        expected = statistics.mean(values) if operation == "mean" else statistics.median(values)
        if not _close_number(row.get("y"), expected):
            issues.append({"field": label + ".y", "reason": "plotted value does not equal the recomputed %s of its source operands" % operation, "expected": expected, "actual": row.get("y"), "blocking": True})
        error_type = _error_type(transformation.get("error"))
        if error_type == "NONE":
            error_type = None
        if error_type not in (None, "SD", "SEM"):
            issues.append({"field": label + ".err", "reason": "unsupported aggregate error declaration: %s" % error_type, "blocking": True})
            return
        expected_error = None
        if error_type in {"SD", "SEM"}:
            if n < 2:
                issues.append({"field": label + ".err", "reason": "sample SD/SEM cannot be recomputed for fewer than two operands", "blocking": True})
                return
            expected_error = statistics.stdev(values)
            if error_type == "SEM":
                expected_error /= math.sqrt(n)
        if expected_error is None:
            if row.get("err") is not None:
                issues.append({"field": label + ".err", "reason": "an error bar was added without a supported aggregate error declaration", "blocking": True})
        elif not _close_number(row.get("err"), expected_error):
            issues.append({"field": label + ".err", "reason": "error magnitude does not equal the recomputed %s of all source operands" % error_type, "expected": expected_error, "actual": row.get("err"), "blocking": True})
        if row.get("significance") is not None or any(key in source for key in _SUMMARY_LINKED_FIELDS):
            issues.append({"field": label + ".source", "reason": "aggregate/box summary must not inherit replicate error, n, or significance fields", "blocking": True})
        return

    # Full Tukey/R7 verification, including each outlier value/source pair.
    box = row.get("box")
    if not isinstance(box, dict):
        issues.append({"field": label + ".box", "reason": "boxplot operation requires complete box statistics", "blocking": True})
        return
    q1 = percentile_linear(values, 0.25)
    median = percentile_linear(values, 0.5)
    q3 = percentile_linear(values, 0.75)
    iqr = q3 - q1
    low = min((value for value in values if value >= q1 - 1.5 * iqr), default=min(values))
    high = max((value for value in values if value <= q3 + 1.5 * iqr), default=max(values))
    expected_scalars = {"q1": q1, "median": median, "q3": q3, "whisker_low": low, "whisker_high": high}
    for field, expected in expected_scalars.items():
        if not _close_number(box.get(field), expected):
            issues.append({"field": label + ".box." + field, "reason": "box statistic does not equal deterministic Tukey/R7 recomputation", "expected": expected, "actual": box.get(field), "blocking": True})
    if not _close_number(row.get("y"), median):
        issues.append({"field": label + ".y", "reason": "box scalar y must be the recomputed median", "expected": median, "actual": row.get("y"), "blocking": True})
    if row.get("err") is not None:
        issues.append({"field": label + ".err", "reason": "box summary cannot inherit or display a replicate error bar", "blocking": True})
    if row.get("significance") is not None or any(key in source for key in _SUMMARY_LINKED_FIELDS):
        issues.append({"field": label + ".source", "reason": "aggregate/box summary must not inherit replicate error, n, or significance fields", "blocking": True})
    if transformation.get("method") != SUPPORTED_BOX_METHOD or type(transformation.get("n")) is not int or transformation.get("n") != n:
        issues.append({"field": label + ".transformation", "reason": "box method or n declaration differs from deterministic Tukey/R7 recomputation", "blocking": True})
    expected_outliers = [(value, operand) for value, operand in zip(values, operands) if value < low or value > high]
    actual_outliers = box.get("outliers")
    if not isinstance(actual_outliers, list) or len(actual_outliers) != len(expected_outliers):
        issues.append({"field": label + ".box.outliers", "reason": "box outlier list differs from deterministic recomputation", "expected": len(expected_outliers), "blocking": True})
        return
    for index, (actual, (expected_value, expected_source)) in enumerate(zip(actual_outliers, expected_outliers), 1):
        if not isinstance(actual, dict) or not _close_number(actual.get("value"), expected_value) or not _same_source_locator(actual.get("source"), expected_source):
            issues.append({"field": label + ".box.outliers[%d]" % index, "reason": "outlier value/source pair differs from its source operand", "blocking": True})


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

    def validate_operand(source, label, normalized=None, series_name=None, panel_group=None, group_identity=None, alias_allowed=False, typed_x=False):
        if not isinstance(source, dict):
            issues.append({"field": label, "reason": "source locator is not an object", "blocking": True})
            return
        required = [key for key in ("table", "column", "row", "raw_value") if key not in source]
        if required:
            issues.append({"field": label, "reason": "missing source fields: %s" % ", ".join(required), "blocking": True})
            return
        matches = _matching_tables(tables, source.get("table"))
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
        try:
            source_row = int(source.get("row", -1))
            rows = [row for row in table["rows"] if int(row["row"]) == source_row]
        except (TypeError, ValueError, OverflowError):
            rows = []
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
                    continue
                linked_actual = rows[0]["values"][column]
                if raw_key not in source and raw_key == "series_raw":
                    issues.append({"field": label, "reason": "group identity requires an explicit series_raw snapshot in column %s" % column, "blocking": True})
                    continue
                if raw_key not in source:
                    # The table/row/column locator already identifies this cell.  Fill
                    # redundant non-identity snapshots so normalized x/n/error fields
                    # are still checked for minimal reviewed specifications.
                    source[raw_key] = linked_actual
                elif not ((_identity_key(linked_actual) == _identity_key(source[raw_key]))
                          if raw_key == "series_raw" or (raw_key == "x_raw" and typed_x)
                          else _same_raw(linked_actual, source[raw_key])):
                    issues.append({"field": label, "reason": "linked raw value is mismatched in column %s" % column, "blocking": True})
                    continue
                evidence.append({"claim": "%s = %s" % (column, quote_cell(linked_actual)), "row": int(source["row"]), "field": column, "table": table["name"], "file": table["file"], "quote": quote_cell(linked_actual), "verification": "exact_linked_cell_match"})
        if "suppressed_error" in source:
            suppressed = source.get("suppressed_error")
            if not isinstance(suppressed, dict) or not suppressed.get("column"):
                issues.append({"field": label + ".suppressed_error", "reason": "suppressed error evidence requires a linked source column", "blocking": True})
            else:
                column = suppressed["column"]
                if column not in rows[0]["values"]:
                    issues.append({"field": label + ".suppressed_error", "reason": "suppressed error source column not found: %s" % column, "blocking": True})
                else:
                    linked_actual = rows[0]["values"][column]
                    if "raw_value" not in suppressed:
                        suppressed["raw_value"] = linked_actual
                    if not _same_raw(linked_actual, suppressed["raw_value"]):
                        issues.append({"field": label + ".suppressed_error", "reason": "suppressed error snapshot does not match its exact source cell", "blocking": True})
                    else:
                        evidence.append({"claim": "%s = %s (suppressed by error_type=NONE)" % (column, quote_cell(linked_actual)), "row": int(source["row"]), "field": column, "table": table["name"], "file": table["file"], "quote": quote_cell(linked_actual), "verification": "exact_suppressed_cell_match"})
        if panel_group:
            if not source.get("series_column") or "series_raw" not in source:
                issues.append({"field": label + ".series", "reason": "declared grouped panel requires actual group-cell provenance for every row and derived operand", "blocking": True})
            elif _exact_column([source.get("series_column")], panel_group) != source.get("series_column") and source.get("series_column") != panel_group:
                issues.append({"field": label + ".series", "reason": "row group column differs from the panel's declared group source", "blocking": True})
        if group_identity is not None:
            if not isinstance(group_identity, dict):
                issues.append({"field": label + ".series", "reason": "structured group_identity must be an object", "blocking": True})
            else:
                identity_matches = (
                    source.get("series_column") == group_identity.get("series_column") and
                    _identity_key(source.get("series_raw")) == _identity_key(group_identity.get("series_raw")) and
                    source.get("column") == group_identity.get("value_column")
                )
                if not identity_matches:
                    issues.append({"field": label + ".series", "reason": "row/operand does not match the series' structured group identity", "expected": group_identity, "blocking": True})
                elif series_name is not None and not alias_allowed:
                    expected_name = quote_cell(group_identity.get("series_raw"))
                    if group_identity.get("multi_measurement"):
                        expected_name += " | " + quote_cell(group_identity.get("value_column"))
                    if quote_cell(series_name) != expected_name:
                        issues.append({"field": label + ".series", "reason": "display name differs from structured group identity; set display_alias true for a deliberate alias", "expected": expected_name, "actual": series_name, "blocking": True})
        if normalized is not None:
            if source.get("x_column") and "x_raw" in source and "x" in normalized:
                x_matches = (_identity_key(normalized.get("x")) == _identity_key(source.get("x_raw"))) if typed_x else _same_raw(normalized.get("x"), source.get("x_raw"))
                if not x_matches:
                    issues.append({"field": label + ".x", "reason": "normalized field does not match linked source cell", "blocking": True})
            if source.get("n_column"):
                expected_n = _parse_n(source.get("n_raw"))
                actual_n = normalized.get("n")
                if source.get("n_raw") not in (None, "") and expected_n is None:
                    issues.append({"field": label + ".n", "reason": "linked n cell is not a strict positive integer", "raw_value": source.get("n_raw"), "blocking": False})
                if actual_n is not None and (type(actual_n) is not int or actual_n <= 0 or actual_n != expected_n):
                    issues.append({"field": label + ".n", "reason": "normalized n does not match the strict positive integer in the linked source cell", "blocking": True})
                elif actual_n is None and expected_n is not None:
                    issues.append({"field": label + ".n", "reason": "valid linked sample size was not propagated", "blocking": True})
            if source.get("significance_column") and "significance_raw" in source and normalized.get("significance") is not None and not _same_raw(normalized.get("significance"), source.get("significance_raw")):
                issues.append({"field": label + ".significance", "reason": "normalized significance does not match linked source cell", "blocking": True})
            if source.get("error_column"):
                expected_error = as_float(source.get("error_raw"))
                if expected_error is None or not math.isfinite(expected_error) or normalized.get("err") is None:
                    issues.append({"field": label + ".err", "reason": "selected error cell is missing, non-numeric, non-finite, or was not propagated to an error bar", "raw_value": source.get("error_raw"), "blocking": False})
                else:
                    try:
                        if (source.get("transformation") or {}).get("operation") == "affine":
                            expected_error = _apply_affine_chain(source, expected_error, error_magnitude=True)
                    except (ValueError, TypeError, OverflowError) as exc:
                        issues.append({"field": label + ".err", "reason": "error transformation could not be verified: %s" % exc, "blocking": True})
                        expected_error = None
                    if expected_error is not None and not _close_number(normalized.get("err"), expected_error):
                        issues.append({"field": label + ".err", "reason": "error magnitude does not match linked source cell and declared affine chain", "blocking": True})

    for panel in spec.get("panels", []):
        panel_group = panel.get("series_column") or panel.get("group_by")
        numeric_chart = bool(panel.get("chart_type"))
        numeric_x = (panel.get("chart_type") == "scatter" or panel.get("x_scale") == "log" or
                     (panel.get("chart_type") == "line" and any(
                         as_float(row.get("x")) is not None and math.isfinite(as_float(row.get("x")))
                         for entry in panel.get("series", []) for row in entry.get("rows", []))))
        typed_x = not numeric_x
        for series in panel.get("series", []):
            group_identity = series.get("group_identity")
            alias_allowed = bool(series.get("display_alias") or series.get("name_is_alias") or spec.get("review_status") == "agent_confirmed")
            seen_identities = set()
            for row_index, row in enumerate(series.get("rows", []), 1):
                label = "panels.%s.%s.row%d" % (panel.get("panel_id"), series.get("name"), row_index)
                source = row.get("source", {})
                if not isinstance(source, dict):
                    validate_operand(source, label)
                    continue
                operands_present = "operands" in source
                operands = source.get("operands") if operands_present else None
                operand_sources = []
                if operands_present and isinstance(operands, list):
                    for op_index, operand in enumerate(operands, 1):
                        validate_operand(operand, label + ".operand%d" % op_index, panel_group=panel_group, group_identity=group_identity, typed_x=typed_x)
                        if isinstance(operand, dict):
                            operand_sources.append((op_index, operand))
                        if isinstance(operand, dict) and operand.get("series_column"):
                            seen_identities.add(_identity_key({"series_column": operand.get("series_column"), "series_raw": operand.get("series_raw"), "value_column": operand.get("column")}))
                elif not operands_present:
                    validate_operand(source, label, normalized=row, series_name=series.get("name"), panel_group=panel_group, group_identity=group_identity, alias_allowed=alias_allowed, typed_x=typed_x)
                    if source.get("series_column"):
                        seen_identities.add(_identity_key({"series_column": source.get("series_column"), "series_raw": source.get("series_raw"), "value_column": source.get("column")}))
                excluded = source.get("excluded_operands") or []
                if isinstance(excluded, list):
                    for ex_index, item in enumerate(excluded, 1):
                        excluded_source = item.get("source") if isinstance(item, dict) else None
                        validate_operand(excluded_source, label + ".excluded%d" % ex_index, panel_group=panel_group, group_identity=group_identity, typed_x=typed_x)
                        if isinstance(item, dict) and isinstance(excluded_source, dict):
                            if "raw_value" not in item or not _same_raw(item.get("raw_value"), excluded_source.get("raw_value")):
                                issues.append({"field": label + ".excluded%d" % ex_index, "reason": "excluded diagnostic value does not match its exact source operand", "blocking": True})
                            try:
                                excluded_value = _apply_affine_chain(excluded_source, excluded_source.get("raw_value"))
                            except (ValueError, TypeError, OverflowError) as exc:
                                if excluded_source.get("transformation"):
                                    issues.append({"field": label + ".excluded%d.transformation" % ex_index, "reason": "excluded operand transformation is invalid: %s" % exc, "blocking": True})
                            else:
                                issues.append({"field": label + ".excluded%d" % ex_index, "reason": "finite numeric source operand cannot be omitted from derived statistics", "blocking": True})
                if isinstance(row.get("box"), dict):
                    for out_index, outlier in enumerate(row["box"].get("outliers", []), 1):
                        outlier_source = outlier.get("source") if isinstance(outlier, dict) else None
                        validate_operand(outlier_source, label + ".outlier%d" % out_index, panel_group=panel_group, group_identity=group_identity, typed_x=typed_x)
                _validate_derived_row(row, label, issues, numeric_chart=numeric_chart)
                derived_operation = (source.get("transformation") or {}).get("operation")
                if derived_operation in {"mean", "median", "boxplot"} and operand_sources:
                    coordinate_sources = []
                    coordinates_complete = True
                    for op_index, operand in operand_sources:
                        if not operand.get("x_column") or "x_raw" not in operand:
                            issues.append({"field": label + ".operand%d.x" % op_index, "reason": "derived x/category requires linked coordinate provenance", "blocking": True})
                            coordinates_complete = False
                        else:
                            coordinate_sources.append(operand.get("x_raw"))

                    def coordinate_key(value):
                        if typed_x:
                            return _identity_key(value)
                        number = as_float(value)
                        return ("number", number) if number is not None and math.isfinite(number) else ("invalid", _identity_key(value))

                    if coordinates_complete and coordinate_sources:
                        identities = {coordinate_key(value) for value in coordinate_sources}
                        if len(identities) != 1:
                            issues.append({"field": label + ".x", "reason": "derived summary combines operands with different x/category identities", "blocking": True})
                        elif coordinate_key(row.get("x")) != next(iter(identities)):
                            issues.append({"field": label + ".x", "reason": "derived summary x/category does not match its source operands", "blocking": True})
                aggregation = panel.get("aggregate")
                if aggregation is not None:
                    expected_operation = str(aggregation.get("statistic", "mean")).lower() if isinstance(aggregation, dict) else None
                    if derived_operation != expected_operation:
                        issues.append({"field": label + ".aggregate", "reason": "compiled row does not implement the panel's declared aggregate statistic", "expected": expected_operation, "actual": derived_operation, "blocking": True})
                    elif isinstance(aggregation, dict) and "error_type" in aggregation:
                        requested_aggregate_error = _error_type(aggregation.get("error_type"))
                        actual_aggregate_error = _error_type((source.get("transformation") or {}).get("error"))
                        if requested_aggregate_error == "NONE":
                            requested_aggregate_error = None
                        if actual_aggregate_error == "NONE":
                            actual_aggregate_error = None
                        if requested_aggregate_error != actual_aggregate_error:
                            issues.append({"field": label + ".error_type", "reason": "compiled aggregate error differs from the explicit aggregate declaration", "expected": requested_aggregate_error, "actual": actual_aggregate_error, "blocking": True})
                if panel.get("chart_type") == "box" and derived_operation != "boxplot":
                    issues.append({"field": label + ".box", "reason": "compiled box panel contains a row without verified boxplot operands/statistics", "blocking": True})
                if derived_operation in {"mean", "median"}:
                    expected_error_type = _error_type((source.get("transformation") or {}).get("error"))
                    declared_error_type = series.get("error_type") or panel.get("error_type")
                    if expected_error_type in {"SD", "SEM"} and declared_error_type != expected_error_type:
                        issues.append({"field": label + ".error_type", "reason": "series/panel error semantics differ from the verified aggregate calculation", "expected": expected_error_type, "actual": declared_error_type, "blocking": True})
                if not operands_present and not source.get("transformation") and as_float(row.get("y")) is not None and not _same_raw(row.get("y"), source.get("raw_value")):
                    issues.append({"field": label + ".y", "reason": "normalized y differs from source raw_value without a declared transformation", "blocking": True})
            if panel_group and len(seen_identities) > 1 and group_identity is None:
                issues.append({"field": "panels.%s.%s.group_identity" % (panel.get("panel_id"), series.get("name")), "reason": "one display series contains multiple structured source-group identities", "blocking": True})
    return issues, evidence


def _validate_compiled_declarations(spec, issues):
    """Check declarations whose reapplication is skipped for an already-compiled spec."""
    for panel in spec.get("panels", []):
        for series in panel.get("series", []):
            transform = series.get("transform") or panel.get("transform")
            if not transform:
                continue
            label = "panels.%s.%s.transform" % (panel.get("panel_id"), series.get("name"))
            if not isinstance(transform, dict):
                issues.append({"field": label, "reason": "compiled affine declaration must be an object", "blocking": True})
                continue
            if transform.get("operation", "affine") != "affine":
                issues.append({"field": label + ".operation", "reason": "unknown transformation operation: %s" % transform.get("operation"), "blocking": True})
                continue
            factor = as_float(transform.get("scale", 1.0))
            offset = as_float(transform.get("offset", 0.0))
            if factor is None or factor == 0:
                issues.append({"field": label + ".scale", "reason": "compiled affine scale must be finite and nonzero", "blocking": True})
            if offset is None:
                issues.append({"field": label + ".offset", "reason": "compiled affine offset must be finite", "blocking": True})
            if factor is None or factor == 0 or offset is None:
                continue
            unit_declaration = _affine_unit_declaration(transform)
            for row_index, row in enumerate(series.get("rows", []), 1):
                source = row.get("source") if isinstance(row.get("source"), dict) else {}
                chain = source.get("transformation_chain") or ([source.get("transformation")] if source.get("transformation") else [])
                matches = any(
                    isinstance(step, dict) and step.get("operation") == "affine" and
                    _close_number(step.get("scale", 1.0), factor) and
                    _close_number(step.get("offset", 0.0), offset) and
                    all(step.get(key) == value for key, value in unit_declaration.items())
                    for step in chain
                )
                if not matches:
                    issues.append({"field": label + "[%d]" % row_index, "reason": "compiled source chain does not contain the declared affine scale/offset and unit metadata", "blocking": True})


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
    else:
        _validate_compiled_declarations(spec, issues)
    spec["compilation_status"] = "compiled"
    for panel in spec.get("panels", []):
        for series in panel.get("series", []):
            seen = set()
            for row in series.get("rows", []):
                value, error = as_float(row.get("y")), as_float(row.get("err"))
                if row.get("n") is not None and (type(row.get("n")) is not int or row.get("n") <= 0):
                    issues.append({"field": "panels.%s.%s.rows.n" % (panel.get("panel_id"), series.get("name")), "reason": "n must be a strict positive integer; booleans and fractional values are not sample sizes", "blocking": True})
                finite_y = value is not None and math.isfinite(value)
                finite_x = as_float(row.get("x")) is not None
                numeric_x = panel.get("chart_type") == "scatter" or panel.get("x_scale") == "log"
                missing_categorical_x = not numeric_x and (row.get("x") is None or (isinstance(row.get("x"), str) and not row.get("x").strip()))
                plottable = finite_y and (finite_x if numeric_x else not missing_categorical_x)
                if finite_y and missing_categorical_x:
                    issues.append({"field": "panels.%s.%s.rows.x" % (panel.get("panel_id"), series.get("name")), "reason": "missing categorical x coordinate; row omitted instead of drawing an empty category", "blocking": False})
                key = _identity_key(row.get("x"))
                if plottable and panel.get("chart_type") in {"bar", "heatmap", "box"} and key in seen:
                    issues.append({"field": "panels.%s.%s.rows" % (panel.get("panel_id"), series.get("name")), "reason": "duplicate x/category coordinate among finite plottable rows would occlude a mark; aggregate explicitly or correct source selection", "blocking": True})
                if plottable:
                    seen.add(key)
                if panel.get("y_scale") == "log" and (value is not None and value <= 0 or error is not None and value is not None and value - error <= 0):
                    issues.append({"field": "panels.%s.%s.rows" % (panel.get("panel_id"), series.get("name")), "reason": "log y scale requires positive values and positive lower error bounds", "blocking": True})
                if panel.get("x_scale") == "log" and (as_float(row.get("x")) is None or as_float(row.get("x")) <= 0):
                    issues.append({"field": "panels.%s.%s.rows" % (panel.get("panel_id"), series.get("name")), "reason": "log x scale requires numeric positive coordinates", "blocking": True})
    # compiled prevents reapplication only; all derivations and cells are verified here.
    source_issues, evidence = validate_sources(spec, tables, manifest=manifest)
    issues.extend(source_issues)
    return spec, issues, evidence
