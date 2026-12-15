import math
from collections import OrderedDict

from .util import as_float, format_number, quote_cell, safe_id, sha256_text


def _nice_axis(low, high, include_zero=False, target=5):
    if include_zero:
        low = min(0.0, low)
        high = max(0.0, high)
    if low == high:
        padding = abs(low) * 0.1 if low else 1.0
        low, high = low - padding, high + padding
        if include_zero:
            low = min(0.0, low)
            high = max(0.0, high)
    rough = (high - low) / max(2, target)
    magnitude = 10.0 ** math.floor(math.log10(rough)) if rough > 0 else 1.0
    normalized = rough / magnitude
    step_norm = 1.0 if normalized <= 1 else 2.0 if normalized <= 2 else 2.5 if normalized <= 2.5 else 5.0 if normalized <= 5 else 10.0
    step = step_norm * magnitude
    start = math.floor(low / step) * step
    end = math.ceil(high / step) * step
    ticks = []
    value = start
    for _ in range(100):
        if value > end + step * 1e-8:
            break
        ticks.append(0.0 if abs(value) < step * 1e-10 else value)
        value += step
    return start, end, ticks


def _log_axis(low, high, issues, panel_id, axis="y"):
    if low <= 0 or high <= 0:
        issues.append({"field": "panels.%s.%s_scale" % (panel_id, axis), "reason": "log scale requires strictly positive plotted and error-bound values", "blocking": True})
        low = max(low, 1e-12)
        high = max(high, low * 10)
    start = math.floor(math.log10(low))
    end = math.ceil(math.log10(high))
    if low == high:
        start -= 1
        end += 1
    ticks = [10.0 ** exponent for exponent in range(start, end + 1)]
    return float(10.0 ** start), float(10.0 ** end), ticks


def _categories(series):
    values = OrderedDict()
    for entry in series:
        for row in entry.get("rows", []):
            key = quote_cell(row.get("x"))
            values.setdefault(key, row.get("x"))
    return list(values.values())


def _sample_size_display(panel, mapped_marks):
    """Summarize only marks that survived mapping, never omitted source rows."""
    pairs = []
    for entry in mapped_marks:
        if type(entry.get("n")) is int and entry.get("n") > 0:
            pairs.append((quote_cell(entry.get("x")), entry.get("series"), entry["n"]))
    if not pairs:
        return ""
    complete_n = len(pairs) == len(mapped_marks)
    unique_n = sorted({item[2] for item in pairs})
    if complete_n and len(unique_n) == 1:
        return "n = %d per plotted group" % unique_n[0]
    if len(pairs) <= 12:
        suffix = "" if complete_n else "; n unspecified for remaining groups"
        return "n: " + "; ".join("%s/%s=%d" % pair for pair in pairs) + suffix
    return "Sample sizes vary by group; see n in data_map.json"


def _primary_entry(panel, series, row, mark_id, source):
    value = as_float(row.get("y"))
    if panel.get("chart_type") == "box" and isinstance(row.get("box"), dict):
        value = as_float(row["box"].get("median"))
    error_value = as_float(row.get("err"))
    if panel.get("chart_type") == "box" or error_value is not None and not math.isfinite(error_value):
        error_value = None
    entry = {
        "mark": mark_id, "mark_type": panel.get("chart_type"), "panel": panel.get("panel_id"),
        "series": series.get("name"), "series_id": series.get("series_id"),
        "table": source.get("table"), "column": source.get("column"), "row": source.get("row"),
        "file": source.get("file"), "value": value, "raw_value": source.get("raw_value"),
        "x": row.get("x"), "y": value, "err": error_value, "n": row.get("n"),
        "significance": row.get("significance"), "source": source,
        "error_type": series.get("error_type") or panel.get("error_type"),
        "display_value": format_number(value, panel.get("number_format") or ".12g"),
        "display_x": format_number(as_float(row.get("x")), panel.get("number_format") or ".12g") if as_float(row.get("x")) is not None and panel.get("chart_type") in {"line", "scatter"} else quote_cell(row.get("x")),
        "auxiliary": [], "box": row.get("box")
    }
    return entry


def _source_key(source, column=None):
    source = source or {}
    return "%s|%s|%s|%s" % (source.get("file"), source.get("table"), source.get("row"), column or source.get("column"))


def _operand_keys(source):
    keys = []
    if not isinstance(source, dict):
        return keys
    keys.append(_source_key(source))
    for raw_key, column_key in (("x_raw", "x_column"), ("error_raw", "error_column"), ("n_raw", "n_column"), ("significance_raw", "significance_column"), ("series_raw", "series_column")):
        if source.get(column_key):
            keys.append(_source_key(source, source[column_key]))
    return keys


def _entry_source_keys(entry):
    keys = []
    if entry.get("source_operands"):
        operands = entry["source_operands"]
    else:
        source = entry.get("source") if isinstance(entry.get("source"), dict) else {}
        operands = source.get("operands") or [source]
    for operand in operands:
        keys.extend(_operand_keys(operand))
    return list(dict.fromkeys(keys))


def _panel_annotation_notes(panel, panel_map, error_marks):
    notes = []
    if error_marks:
        by_series = OrderedDict()
        for mark in error_marks:
            by_series.setdefault(mark.get("series"), set()).add(mark.get("error_type") or "meaning unspecified")
        definitions = []
        for series_name, meanings in by_series.items():
            definitions.append("%s=%s" % (series_name, "/".join(sorted(meanings))))
        preview = "Error bars: " + "; ".join(definitions)
        notes.append(preview if len(definitions) > 1 else preview.replace(list(by_series)[0] + "=", "", 1))
    if panel_map.get("sample_size_display"):
        notes.append(panel_map["sample_size_display"])
    has_significance = any(row.get("significance") for series in panel.get("series", []) for row in series.get("rows", []))
    if has_significance:
        notes.append("Significance: " + (panel.get("significance_meaning") or "meaning unspecified"))
    if panel.get("chart_type") == "box":
        notes.append(panel.get("box_method") or "Box method unspecified")
    return notes


def build_data_map(spec, manifest=None):
    issues = []
    marks = []
    auxiliary = []
    panels = []
    manifest_hash = {entry.get("name"): entry.get("sha256") for entry in (manifest or [])}
    global_format = spec.get("number_format") or ".12g"

    for p_index, panel in enumerate(spec.get("panels", []), 1):
        panel_id = str(panel.get("panel_id") or "panel_%d" % p_index)
        panel["panel_id"] = panel_id
        panel["number_format"] = panel.get("number_format") or global_format
        panel_marks = []
        chart_type = panel.get("chart_type")
        declared_numeric_x = chart_type in {"line", "scatter"} and (chart_type == "scatter" or any(as_float(row.get("x")) is not None and math.isfinite(as_float(row.get("x"))) for entry in panel.get("series", []) for row in entry.get("rows", [])))
        for s_index, series in enumerate(panel.get("series", []), 1):
            series["series_id"] = str(series.get("series_id") or "s%d" % s_index)
            for r_index, row in enumerate(series.get("rows", []), 1):
                if declared_numeric_x:
                    mapped_x = as_float(row.get("x"))
                    if mapped_x is None or not math.isfinite(mapped_x):
                        issues.append({"field": "panels.%s.%s.rows[%d].x" % (panel_id, series.get("name"), r_index), "reason": "numeric x is missing or invalid; row omitted instead of converting panel to categorical coordinates", "blocking": False})
                        continue
                elif row.get("x") is None or (isinstance(row.get("x"), str) and not row.get("x").strip()):
                    issues.append({"field": "panels.%s.%s.rows[%d].x" % (panel_id, series.get("name"), r_index), "reason": "categorical x is missing; row omitted instead of drawing an empty category", "blocking": False})
                    continue
                source = row.get("source", {})
                mark_id = "%s-%s-%s-%d" % (safe_id(panel_id), safe_id(series["series_id"]), {"bar": "bar", "line": "point", "scatter": "point", "box": "box", "heatmap": "cell"}.get(chart_type, "mark"), r_index)
                mapped_y = as_float(row.get("y"))
                if chart_type == "box" and isinstance(row.get("box"), dict):
                    mapped_y = as_float(row["box"].get("median"))
                if mapped_y is None or not math.isfinite(mapped_y):
                    issues.append({"field": "panels.%s.%s.rows[%d]" % (panel_id, series.get("name"), r_index), "reason": "missing, non-numeric, or non-finite y/median was not converted to zero or drawn", "blocking": False})
                    continue
                entry = _primary_entry(panel, series, row, mark_id, source)
                if source.get("file") in manifest_hash:
                    entry["source_sha256"] = manifest_hash[source.get("file")]
                if entry.get("err") is not None:
                    error_id = mark_id + "-error"
                    aux = dict(entry)
                    error_source = dict(source)
                    if source.get("error_column"):
                        error_source.update({"column": source["error_column"], "raw_value": source.get("error_raw")})
                    aux.update({"mark": error_id, "mark_type": "error_bar", "parent": mark_id, "value": entry["err"], "raw_value": error_source.get("raw_value"), "table": error_source.get("table"), "file": error_source.get("file"), "column": error_source.get("column"), "source": error_source, "lower": entry["y"] - entry["err"] if entry["y"] is not None else None, "upper": entry["y"] + entry["err"] if entry["y"] is not None else None, "auxiliary": []})
                    auxiliary.append(aux)
                    entry["auxiliary"].append(error_id)
                if chart_type == "box" and isinstance(row.get("box"), dict):
                    for out_index, outlier in enumerate(row["box"].get("outliers", []), 1):
                        outlier_id = "%s-outlier-%d" % (mark_id, out_index)
                        aux = dict(entry)
                        outlier_source = outlier.get("source", entry["source"])
                        aux.update({"mark": outlier_id, "mark_type": "box_outlier", "parent": mark_id, "value": outlier.get("value"), "raw_value": outlier_source.get("raw_value"), "y": outlier.get("value"), "table": outlier_source.get("table"), "file": outlier_source.get("file"), "column": outlier_source.get("column"), "row": outlier_source.get("row"), "source": outlier_source, "auxiliary": []})
                        auxiliary.append(aux)
                        entry["auxiliary"].append(outlier_id)
                marks.append(entry)
                panel_marks.append(entry)
        if chart_type == "line":
            by_series = OrderedDict()
            for entry in panel_marks:
                by_series.setdefault(entry["series_id"], []).append(entry)
            for series_entries in by_series.values():
                for seg_index in range(len(series_entries) - 1):
                    left, right = series_entries[seg_index], series_entries[seg_index + 1]
                    segment_id = "%s-segment-%d" % (left["mark"].rsplit("-", 1)[0], seg_index + 1)
                    auxiliary.append({
                        "mark": segment_id, "mark_type": "line_segment", "panel": panel_id,
                        "series": left["series"], "series_id": left["series_id"], "parents": [left["mark"], right["mark"]],
                        "value": [left["value"], right["value"]], "source_operands": [left["source"], right["source"]],
                        "table": left["table"], "column": left["column"], "row": [left["row"], right["row"]]
                    })
        all_values = []
        for entry in panel_marks:
            candidates = [entry.get("y")]
            if entry.get("err") is not None and entry.get("y") is not None:
                candidates.extend([entry["y"] - entry["err"], entry["y"] + entry["err"]])
            if isinstance(entry.get("box"), dict):
                candidates.extend([entry["box"].get("whisker_low"), entry["box"].get("whisker_high")])
                candidates.extend([item.get("value") for item in entry["box"].get("outliers", [])])
            all_values.extend(value for value in candidates if value is not None and math.isfinite(value))
        if not all_values:
            issues.append({"field": "panels.%s.series" % panel_id, "reason": "panel has no finite numeric values"})
            continue
        low, high = min(all_values), max(all_values)
        if panel.get("y_scale") == "log":
            domain_low, domain_high, tick_values = _log_axis(low, high, issues, panel_id)
        else:
            domain_low, domain_high, tick_values = _nice_axis(low, high, include_zero=chart_type == "bar")
        y_ticks = [{"tick": "%s-y-tick-%d" % (panel_id, index), "value": value, "label": format_number(value, panel["number_format"])} for index, value in enumerate(tick_values, 1)]
        categorical_by_key = OrderedDict()
        for entry in panel_marks:
            categorical_by_key.setdefault(quote_cell(entry.get("x")), entry.get("x"))
        categorical = list(categorical_by_key.values())
        numeric_x = declared_numeric_x and categorical and all(as_float(value) is not None and math.isfinite(as_float(value)) for value in categorical)
        x_ticks, x_domain = [], None
        if numeric_x:
            x_values = [as_float(value) for value in categorical]
            if panel.get("x_scale") == "log":
                x_low, x_high, x_tick_values = _log_axis(min(x_values), max(x_values), issues, panel_id, axis="x")
            else:
                x_low, x_high, x_tick_values = _nice_axis(min(x_values), max(x_values), include_zero=False)
            x_domain = [x_low, x_high]
            x_ticks = [{"tick": "%s-x-tick-%d" % (panel_id, index), "value": value, "label": format_number(value, panel["number_format"])} for index, value in enumerate(x_tick_values, 1)]
        else:
            x_ticks = [{"tick": "%s-x-tick-%d" % (panel_id, index), "value": index - 1, "label": quote_cell(value)} for index, value in enumerate(categorical, 1)]
        panel_record = {
            "panel_id": panel_id, "chart_type": chart_type, "y_min": domain_low, "y_max": domain_high,
            "y_scale": panel.get("y_scale", "linear"), "x_scale": panel.get("x_scale", "linear"),
            "x_kind": "numeric" if numeric_x else "categorical", "x_domain": x_domain,
            "categories": [quote_cell(value) for value in categorical], "x_ticks": x_ticks, "y_ticks": y_ticks,
            "value_min": low, "value_max": high, "sample_size_display": _sample_size_display(panel, panel_marks),
            "primary_mark_ids": [entry["mark"] for entry in panel_marks]
        }
        panel_record["annotation_notes"] = _panel_annotation_notes(panel, panel_record, [aux for aux in auxiliary if aux.get("panel") == panel_id and aux.get("mark_type") == "error_bar"])
        panel_record["significance_meaning"] = panel.get("significance_meaning")
        panel_record["significance_source"] = panel.get("significance_source")
        panels.append(panel_record)
    for entry in marks + auxiliary:
        source = entry.get("source") if isinstance(entry.get("source"), dict) else {}
        entry["source_key"] = _source_key(source)
        entry["source_keys"] = _entry_source_keys(entry)
    source_index = OrderedDict()
    for entry in marks + auxiliary:
        for key in entry.get("source_keys", []):
            source_index.setdefault(key, []).append(entry["mark"])
    by_mark = OrderedDict((entry["mark"], entry.get("source_keys", [])) for entry in marks + auxiliary)
    for mark_id, keys in by_mark.items():
        for key in keys:
            if mark_id not in source_index.get(key, []):
                issues.append({"field": "data_map.bidirectional_index", "reason": "reverse index missing %s -> %s" % (key, mark_id), "blocking": True})
    data_map = {
        "schema": "source-value-chart-data-map/v1", "case_id": spec.get("case_id"),
        "spec_sha256": sha256_text(__import__("json").dumps(spec, ensure_ascii=False, sort_keys=True)),
        "marks": marks, "auxiliary_marks": auxiliary, "panels": panels,
        "source_to_marks": source_index, "mark_to_source": by_mark,
        "counts": {"primary": len(marks), "auxiliary": len(auxiliary), "total_data_bearing": len(marks) + len(auxiliary)},
        "numeric_display_policy": "All numeric mark labels and tick labels are precomputed here; the renderer performs coordinate transforms only.",
        "missing_value_policy": "Missing values are omitted and reported, never converted to zero."
    }
    ids = [entry["mark"] for entry in marks + auxiliary]
    if len(ids) != len(set(ids)):
        issues.append({"field": "data_map.marks", "reason": "duplicate mark IDs generated"})
    return data_map, issues
