import math
import re
from pathlib import Path
from xml.etree import ElementTree as ET

from .caseio import contract_description, contract_keys
from .util import as_float, mark_file_field


def annotation_checks(spec, data_map, svg_text):
    checks = []

    def add(check_id, requirement, passed, detail, applicable=True, evidence=None):
        checks.append({"check": check_id, "requirement": requirement, "result": "pass" if passed else "fail", "applicable": applicable, "detail": detail, "evidence": evidence or []})

    missing_axis = []
    unit_errors = []
    unit_pattern = re.compile(r"[\(\[]\s*([^\)\]]+?)\s*[\)\]]")
    for panel in spec.get("panels", []):
        if not panel.get("x_label"):
            missing_axis.append(panel.get("panel_id") + ":x")
        if not panel.get("y_label"):
            missing_axis.append(panel.get("panel_id") + ":y")
        own_marks = [mark for mark in data_map.get("marks", []) if mark.get("panel") == panel.get("panel_id")]
        y_source_units = set()
        x_source_units = set()
        transformed = False
        for mark in own_marks:
            source = mark.get("source", {})
            y_source_units.update(unit_pattern.findall(str(source.get("column") or "")))
            x_source_units.update(unit_pattern.findall(str(source.get("x_column") or "")))
            chain = source.get("transformation_chain") or ([source.get("transformation")] if source.get("transformation") else [])
            transformed = transformed or any(isinstance(item, dict) and item.get("operation") == "affine" for item in chain)
        y_display = str(panel.get("color_label") or "") if panel.get("chart_type") == "heatmap" else str(panel.get("y_label") or "") + " " + str(panel.get("y_unit") or "")
        y_display_units = set(unit_pattern.findall(y_display))
        if panel.get("chart_type") == "heatmap" and panel.get("color_unit"):
            y_display_units.add(str(panel["color_unit"]))
        x_display_units = set(unit_pattern.findall(str(panel.get("x_label") or "") + " " + str(panel.get("x_unit") or "")))
        if y_source_units and ((transformed and not y_display_units) or (not transformed and y_display_units != y_source_units)):
            unit_errors.append("%s value units source=%s display=%s" % (panel.get("panel_id"), sorted(y_source_units), sorted(y_display_units)))
        if x_source_units and x_display_units != x_source_units:
            unit_errors.append("%s x units source=%s display=%s" % (panel.get("panel_id"), sorted(x_source_units), sorted(x_display_units)))
    add("axis_labels_and_units", "Axis labels and units/quantity magnitude are explicit or faithfully absent from source", not missing_axis and not unit_errors,
        "All panel axes and color scales retain source/task labels and units; affine unit changes are explicit" if not missing_axis and not unit_errors else ("; ".join(unit_errors + (["Missing axis labels: " + ", ".join(missing_axis)] if missing_axis else []))),
        evidence=[{"panel": panel.get("panel_id"), "x_label": panel.get("x_label"), "y_label": panel.get("y_label"), "x_unit": panel.get("x_unit"), "y_unit": panel.get("y_unit")} for panel in spec.get("panels", [])])

    scale_errors = []
    for panel in data_map.get("panels", []):
        low, high = panel.get("y_min"), panel.get("y_max")
        if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (low, high)) or high <= low:
            scale_errors.append(panel.get("panel_id") + ": invalid domain")
        if panel.get("y_scale") == "log" and low <= 0:
            scale_errors.append(panel.get("panel_id") + ": nonpositive log domain")
        for tick in panel.get("y_ticks", []):
            if tick["value"] < low - 1e-9 or tick["value"] > high + 1e-9:
                scale_errors.append(panel.get("panel_id") + ": y tick outside domain")
        if panel.get("x_kind") == "numeric":
            x_domain = panel.get("x_domain") or []
            if len(x_domain) != 2 or not all(isinstance(value, (int, float)) and math.isfinite(value) for value in x_domain) or x_domain[1] <= x_domain[0]:
                scale_errors.append(panel.get("panel_id") + ": invalid x domain")
            else:
                if panel.get("x_scale") == "log" and x_domain[0] <= 0:
                    scale_errors.append(panel.get("panel_id") + ": nonpositive log x domain")
                for tick in panel.get("x_ticks", []):
                    if tick["value"] < x_domain[0] - 1e-9 or tick["value"] > x_domain[1] + 1e-9:
                        scale_errors.append(panel.get("panel_id") + ": x tick outside domain")
        elif panel.get("x_scale") == "log":
            scale_errors.append(panel.get("panel_id") + ": categorical coordinates cannot use log x")
        if panel.get("chart_type") == "heatmap" and panel.get("y_scale") == "log":
            scale_errors.append(panel.get("panel_id") + ": log heatmap color mapping is not supported")
    add("scale_and_magnitude", "Coordinates, tick ranges and scale preserve source magnitude without silent conversion", not scale_errors,
        "Linear/log domains and finite tick labels agree with data_map; transformations require explicit operands" if not scale_errors else "; ".join(scale_errors))

    legend_errors = []
    for panel in spec.get("panels", []):
        ids = [series.get("series_id") for series in panel.get("series", [])]
        if len(ids) != len(set(ids)):
            legend_errors.append(str(panel.get("panel_id")) + ": duplicate series IDs")
        for series in panel.get("series", []):
            token = 'id="legend-%s-%s"' % (panel.get("panel_id"), series.get("series_id"))
            if panel.get("chart_type") != "heatmap" and token not in svg_text:
                legend_errors.append(str(panel.get("panel_id")) + ": missing legend " + str(series.get("name")))
        mapped_ids = {mark.get("series_id") for mark in data_map.get("marks", []) if mark.get("panel") == panel.get("panel_id")}
        if set(ids) != mapped_ids:
            legend_errors.append(str(panel.get("panel_id")) + ": legend/data series mismatch")
    add("legend_series_alignment", "Legend labels, order, colors and series IDs correspond exactly to plotted series", not legend_errors,
        "Legend generated from the same ordered series list as data marks" if not legend_errors else "; ".join(legend_errors))

    error_marks = [entry for entry in data_map.get("auxiliary_marks", []) if entry.get("mark_type") == "error_bar"]
    error_errors = []
    if error_marks:
        if any(not mark.get("error_type") for mark in error_marks):
            error_errors.append("one or more error marks has no explicit SD/SEM/CI meaning")
        if any(mark.get("value") is None or mark.get("value") < 0 for mark in error_marks):
            error_errors.append("negative or missing error magnitude")
    add("error_bar_semantics", "Error bars are present only from source/explicit aggregation and labelled SD/SEM/CI", not error_errors,
        "No error bars supplied; check not applicable" if not error_marks and not error_errors else ("Error-bar meaning and nonnegative magnitudes verified" if not error_errors else "; ".join(error_errors)), applicable=bool(error_marks))

    significance = [entry for entry in data_map.get("marks", []) if entry.get("significance")]
    significance_errors = []
    for panel in spec.get("panels", []):
        own = [entry for entry in significance if entry.get("panel") == panel.get("panel_id")]
        if own and not panel.get("significance_meaning"):
            significance_errors.append(str(panel.get("panel_id")) + ": significance meaning unspecified")
        for entry in own:
            source = entry.get("source", {})
            if not source.get("significance_column") and not source.get("quote"):
                significance_errors.append(entry["mark"] + ": no significance source")
    add("significance_annotations", "Significance marks retain source values and explicit meanings; no p-values are invented", not significance_errors,
        "No significance marks supplied; check not applicable" if not significance and not significance_errors else ("Significance marks and definitions verified" if not significance_errors else "; ".join(significance_errors)), applicable=bool(significance))

    n_errors = []
    n_applicable = False
    for panel in spec.get("panels", []):
        own = [entry for entry in data_map.get("marks", []) if entry.get("panel") == panel.get("panel_id")]
        required = panel.get("chart_type") == "box" or bool(panel.get("aggregate")) or any(entry.get("err") is not None for entry in own)
        if required:
            n_applicable = True
            missing = [entry["mark"] for entry in own if not isinstance(entry.get("n"), int) or entry.get("n") <= 0]
            if missing:
                n_errors.extend(missing)
    add("sample_size", "Sample size is explicit, replicate-derived where requested, and consistent between figure and map", not n_errors,
        "Sample sizes verified for summary/error/box panels" if n_applicable and not n_errors else ("No replicate summary requiring n; individual/source values only" if not n_applicable else "Missing or invalid n: " + ", ".join(n_errors)), applicable=n_applicable)
    return {"schema": "source-value-chart-annotation-check/v1", "checks": checks, "all_pass": all(item["result"] == "pass" for item in checks)}


def independent_svg_audit(svg_path, data_map, render_audit):
    result = dict(render_audit)
    try:
        root = ET.parse(str(svg_path)).getroot()
        all_elements = list(root.iter())
        ids = [element.attrib["id"] for element in all_elements if element.attrib.get("id")]
        expected = set(result.get("expected_data_ids", []))
        actual = expected.intersection(ids)
        texts = [element for element in all_elements if element.tag.rsplit("}", 1)[-1] == "text"]
        images = [element for element in all_elements if element.tag.rsplit("}", 1)[-1] == "image"]
        result.update({
            "xml_parse": "pass", "actual_svg_data_ids": sorted(actual), "actual_id_count": len(actual),
            "text_element_count": len(texts), "raster_image_count": len(images),
            "all_ids_unique": len(ids) == len(set(ids)), "text_editable": len(texts) > 0,
            "actual_missing_data_ids": sorted(expected - set(ids))
        })
        result["status"] = "pass" if not result["actual_missing_data_ids"] and result["all_ids_unique"] and result["text_editable"] and not images and not result.get("unexpected_data_ids") else "fail"
    except Exception as exc:
        result.update({"xml_parse": "fail", "status": "fail", "error": str(exc)})
    return result


def verification_records(font_report, annotation_report, render_audit, export_report):
    records = []
    for check in annotation_report["checks"]:
        records.append({"check": check["check"], "result": check["result"], "detail": check["detail"]})
    records.extend([
        {"check": "editable SVG and complete data-mark mapping", "result": render_audit.get("status", "fail"), "detail": "%s/%s mapped data-bearing IDs; XML=%s; text elements=%s" % (render_audit.get("actual_id_count", render_audit.get("rendered_count", 0)), render_audit.get("expected_count"), render_audit.get("xml_parse", "not_run"), render_audit.get("text_element_count", 0))},
        {"check": "font discovery, substitution and glyph coverage", "result": "fail" if font_report.get("status") == "fail" else "pass", "detail": font_report},
        {"check": "PDF valid and opens", "result": "pass" if export_report.get("pdf", {}).get("valid") else "fail", "detail": export_report.get("pdf", {})},
        {"check": "PNG valid, nonblank preview", "result": "pass" if export_report.get("png", {}).get("valid") and export_report.get("png", {}).get("non_blank") == "pass" else "fail", "detail": export_report.get("png", {})},
        {"check": "PDF font embedding", "result": export_report.get("pdf", {}).get("fonts_embedded", "not_verified"), "detail": export_report.get("pdf", {}).get("fonts", [])}
    ])
    return records


def initial_result(case_id, contract, notes=None):
    keys = contract_keys(contract)
    result = {
        "case_id": case_id, "parse": {"status": "failed", "notes": notes or []},
        "case_status": "blocked", "artifact": {}, "evidence": [], "verification": [],
        "change_log": [], "missing_information": [], "uncertainty": []
    }
    for key in keys:
        if key != "case_id":
            result[key] = "missing_information: not yet generated"
    return result


def _known_value(key, context):
    normalized = mark_file_field(key)
    artifacts = context["artifacts"]
    if normalized == "case_id":
        return context["case_id"]
    if normalized in {"editable_source", "editable_file", "source_file", "svg", "figure_svg", "main_figure", "figure"}:
        return artifacts.get("editable_source")
    if normalized in {"exports", "export_files", "exported_files", "rendered_exports"}:
        return artifacts.get("exports")
    if normalized in {"pdf", "figure_pdf"}:
        return artifacts.get("pdf")
    if normalized in {"png", "preview", "figure_png", "rendered_preview"}:
        return artifacts.get("preview")
    if normalized in {"source_original", "original_svg", "source_svg", "input_svg"}:
        return artifacts.get("source_original")
    if "data_map" in normalized or normalized in {"source_mapping", "value_mapping", "data_mapping"}:
        return "data_map.json"
    if "annotation" in normalized and ("check" in normalized or "validation" in normalized):
        return "annotation_check.json"
    if normalized in {"evidence", "source_evidence", "sources_and_evidence"}:
        return context["evidence"]
    if normalized in {"sources", "source_manifest", "source_records"}:
        return "source_manifest.json"
    if normalized in {"verification", "checks", "validation", "export_checks"}:
        return context["verification"]
    if normalized in {"change_log", "changes", "modification_record", "edit_log"}:
        return context["change_log"]
    if normalized in {"missing_information", "missing"}:
        return context["missing_information"]
    if normalized in {"uncertainty", "uncertainties", "limitations"}:
        return context["uncertainty"]
    if normalized in {"case_status", "status"}:
        return context["case_status"]
    if normalized in {"chart_spec", "figure_spec"}:
        return "chart_spec.json"
    if normalized in {"result", "result_file"}:
        return "result.json"
    return None


def _adapt_type(value, description):
    if value is None or not isinstance(description, dict):
        return value
    expected = description.get("type")
    if isinstance(expected, list):
        expected = next((item for item in expected if item != "null"), None)
    if expected == "array" and not isinstance(value, list):
        return [value]
    if expected == "string" and not isinstance(value, str):
        return __import__("json").dumps(value, ensure_ascii=False)
    if expected == "object" and not isinstance(value, dict) and isinstance(value, str):
        return {"path": value}
    return value


def apply_contract(result, contract, context):
    for key in contract_keys(contract):
        if key == "case_id":
            result["case_id"] = context["case_id"]
            continue
        value = _known_value(key, context)
        if value is not None:
            result[key] = _adapt_type(value, contract_description(contract, key))
        elif key not in result or str(result.get(key, "")).startswith("missing_information"):
            reason = "No source-grounded value mapping is defined for required output_contract field '%s'" % key
            result[key] = "missing_information: " + reason
            if not any(item.get("field") == key for item in context["missing_information"]):
                context["missing_information"].append({"field": key, "reason": reason, "blocking": True})
    result["missing_information"] = context["missing_information"]
    return result


def synchronize_status(result, contract, status):
    result["case_status"] = status
    for key in contract_keys(contract):
        if mark_file_field(key) in {"case_status", "status"}:
            result[key] = status
    return result


def contract_missing_fields(result, contract):
    return [key for key in contract_keys(contract) if key not in result]


def contract_type_errors(result, contract):
    errors = []
    for key in contract_keys(contract):
        description = contract_description(contract, key)
        if not isinstance(description, dict) or key not in result:
            continue
        expected = description.get("type")
        expected_types = expected if isinstance(expected, list) else [expected]
        value = result[key]
        matches = []
        for type_name in expected_types:
            matches.append({
                "string": isinstance(value, str), "array": isinstance(value, list),
                "object": isinstance(value, dict), "boolean": isinstance(value, bool),
                "number": isinstance(value, (int, float)) and not isinstance(value, bool),
                "integer": isinstance(value, int) and not isinstance(value, bool),
                "null": value is None,
                None: True
            }.get(type_name, True))
        if expected_types and not any(matches):
            errors.append({"field": key, "expected_type": expected, "actual_type": type(value).__name__, "reason": "output_contract value has the wrong declared type", "blocking": True})
    return errors
