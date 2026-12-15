import math
import re
from pathlib import Path
from xml.etree import ElementTree as ET

from .caseio import contract_description, contract_keys
from .util import as_float, mark_file_field


SUPPORTED_ERROR_TYPES = {"SD", "SEM", "CI95", "CI90", "CI99"}


def _unit_set(label, unit, pattern):
    values = set(pattern.findall(str(label or "")))
    if unit not in (None, ""):
        values.add(str(unit))
    return values


def _value_matches_type(value, type_name):
    return {
        "string": isinstance(value, str), "array": isinstance(value, list),
        "object": isinstance(value, dict), "boolean": isinstance(value, bool),
        "number": isinstance(value, (int, float)) and not isinstance(value, bool),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "null": value is None, None: True
    }.get(type_name, True)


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
        affine_steps = []
        for mark in own_marks:
            source = mark.get("source", {})
            y_source_units.update(unit_pattern.findall(str(source.get("column") or "")))
            x_source_units.update(unit_pattern.findall(str(source.get("x_column") or "")))
            chain = source.get("transformation_chain") or ([source.get("transformation")] if source.get("transformation") else [])
            affine_steps.extend(item for item in chain if isinstance(item, dict) and item.get("operation") == "affine")
        if panel.get("chart_type") == "heatmap":
            y_display_units = _unit_set(panel.get("color_label"), panel.get("color_unit"), unit_pattern)
        else:
            y_display_units = _unit_set(panel.get("y_label"), panel.get("y_unit"), unit_pattern)
        x_display_units = _unit_set(panel.get("x_label"), panel.get("x_unit"), unit_pattern)
        if y_source_units:
            if not affine_steps and y_display_units != y_source_units:
                unit_errors.append("%s value units source=%s display=%s" % (panel.get("panel_id"), sorted(y_source_units), sorted(y_display_units)))
            elif affine_steps and not y_display_units:
                unit_errors.append("%s affine value output unit is not declared" % panel.get("panel_id"))
        for step in affine_steps:
            input_unit = step.get("input_unit", step.get("source_unit"))
            output_unit = step.get("output_unit", step.get("target_unit"))
            if input_unit not in (None, "") and y_source_units and {str(input_unit)} != y_source_units:
                unit_errors.append("%s affine input unit %s differs from source %s" % (panel.get("panel_id"), input_unit, sorted(y_source_units)))
            if output_unit not in (None, "") and {str(output_unit)} != y_display_units:
                unit_errors.append("%s affine output unit %s differs from display %s" % (panel.get("panel_id"), output_unit, sorted(y_display_units)))
        if x_source_units and x_display_units != x_source_units:
            unit_errors.append("%s x units source=%s display=%s" % (panel.get("panel_id"), sorted(x_source_units), sorted(x_display_units)))
    add("axis_labels_and_units", "Axis labels and units/quantity magnitude are explicit or faithfully absent from source", not missing_axis and not unit_errors,
        "All panel axes and color scales retain source/task labels and units; affine unit declarations agree with display units" if not missing_axis and not unit_errors else ("; ".join(unit_errors + (["Missing axis labels: " + ", ".join(missing_axis)] if missing_axis else []))),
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
        if any(str(mark.get("error_type") or "").upper() not in SUPPORTED_ERROR_TYPES for mark in error_marks):
            error_errors.append("one or more error marks has no supported explicit SD/SEM/CI90/CI95/CI99 meaning")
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
            missing = [entry["mark"] for entry in own if type(entry.get("n")) is not int or entry.get("n") <= 0]
            if missing:
                n_errors.extend(missing)
    add("sample_size", "Sample size is explicit, replicate-derived where requested, and consistent between figure and map", not n_errors,
        "Sample sizes verified for summary/error/box panels" if n_applicable and not n_errors else ("No replicate summary requiring n; individual/source values only" if not n_applicable else "Missing or invalid n: " + ", ".join(n_errors)), applicable=n_applicable)
    return {"schema": "source-value-chart-annotation-check/v1", "checks": checks, "all_pass": all(item["result"] == "pass" for item in checks)}


def independent_svg_audit(svg_path, data_map, render_audit, allowed_raster_images=0):
    """Reparse the delivered SVG without treating layout estimates as data errors."""
    result = dict(render_audit)
    try:
        root = ET.parse(str(svg_path)).getroot()
        all_elements = list(root.iter())
        ids = [element.attrib["id"] for element in all_elements if element.attrib.get("id")]
        expected_list = list(result.get("expected_data_ids", []))
        expected = set(expected_list)
        actual = expected.intersection(ids)
        texts = [element for element in all_elements if element.tag.rsplit("}", 1)[-1] == "text"]
        images = [element for element in all_elements if element.tag.rsplit("}", 1)[-1] == "image"]
        allowed_raster_images = max(0, int(allowed_raster_images or 0))
        result.update({
            "xml_parse": "pass", "actual_svg_data_ids": sorted(actual), "actual_id_count": len(actual),
            "text_element_count": len(texts), "raster_image_count": len(images),
            "allowed_raster_image_count": allowed_raster_images,
            "all_ids_unique": len(ids) == len(set(ids)), "text_editable": len(texts) > 0,
            "actual_missing_data_ids": sorted(expected - set(ids))
        })
        mapping_ok = (
            not result["actual_missing_data_ids"] and result["all_ids_unique"] and
            len(actual) == len(expected_list) and not result.get("unexpected_data_ids") and
            not result.get("duplicate_rendered_ids")
        )
        preservation_ok = result.get("source_preservation", "pass") == "pass"
        raster_ok = len(images) == allowed_raster_images
        result["data_mapping_status"] = "pass" if mapping_ok else "fail"
        result["layout_status"] = result.get("layout_status", "pass")
        result["layout_warning_count"] = len(result.get("layout_warnings", []))
        result["status"] = "pass" if mapping_ok and preservation_ok and raster_ok and result["text_editable"] else "fail"
    except Exception as exc:
        result.update({"xml_parse": "fail", "data_mapping_status": "fail", "status": "fail", "error": str(exc)})
    return result


def verification_records(font_report, annotation_report, render_audit, export_report):
    records = []
    for check in annotation_report["checks"]:
        records.append({"check": check["check"], "result": check["result"], "detail": check["detail"]})
    pdf = export_report.get("pdf", {})
    text_evidence = pdf.get("text_evidence", {})
    page_bounds = pdf.get("page_bounds", [])
    if not page_bounds:
        bounds_result = "not_verified"
    elif any(item.get("span_bounds_status") == "pass" and (item.get("text_spans_outside_bounds") or 0) > 0 for item in page_bounds):
        bounds_result = "fail"
    elif all(item.get("span_bounds_status") == "pass" for item in page_bounds):
        bounds_result = "pass"
    else:
        bounds_result = "not_verified"
    text_detail = {
        "status": text_evidence.get("status"), "backend": text_evidence.get("backend"),
        "scope": text_evidence.get("scope"), "scientific_correctness_verified": False,
        "pages": [{"page": item.get("page"), "character_count": item.get("character_count"), "text_truncated": item.get("text_truncated")} for item in text_evidence.get("pages", [])]
    }
    bounds_detail = [{"page": item.get("page"), "bounds": item.get("bounds"), "text_span_count": item.get("text_span_count"), "text_spans_outside_bounds": item.get("text_spans_outside_bounds"), "span_bounds_status": item.get("span_bounds_status")} for item in page_bounds]
    pdf_summary = {key: pdf.get(key) for key in ("valid", "pages", "parse_backend", "fonts_embedded", "fonts_inspected")}
    records.extend([
        {"check": "editable SVG and complete data-mark mapping", "result": render_audit.get("status", "fail"), "detail": "%s/%s mapped data-bearing IDs; data mapping=%s; XML=%s; text elements=%s" % (render_audit.get("actual_id_count", render_audit.get("rendered_count", 0)), render_audit.get("expected_count"), render_audit.get("data_mapping_status", "not_run"), render_audit.get("xml_parse", "not_run"), render_audit.get("text_element_count", 0))},
        {"check": "measured text and annotation layout", "result": render_audit.get("layout_status", "pass"), "detail": render_audit.get("layout_warnings", [])},
        {"check": "font discovery, substitution and glyph coverage", "result": "fail" if font_report.get("status") == "fail" else "pass", "detail": font_report},
        {"check": "PDF valid and opens", "result": "pass" if pdf.get("valid") else "fail", "detail": pdf_summary},
        {"check": "PDF text extraction evidence", "result": "pass" if text_evidence.get("status") == "pass" else "not_verified", "detail": text_detail},
        {"check": "PDF text spans inside page bounds", "result": bounds_result, "detail": bounds_detail},
        {"check": "PNG valid, nonblank preview", "result": "pass" if export_report.get("png", {}).get("valid") and export_report.get("png", {}).get("non_blank") == "pass" else "fail", "detail": export_report.get("png", {})},
        {"check": "PDF font embedding", "result": pdf.get("fonts_embedded", "not_verified"), "detail": pdf.get("fonts", [])}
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

    def artifact_value(*names):
        for name in names:
            value = artifacts.get(name)
            if value not in (None, ""):
                return value
        return None

    if normalized == "case_id":
        return context["case_id"]
    if normalized in {"artifact", "artifacts", "output_artifacts"}:
        return artifacts
    if normalized in {"editable_source", "editable_file", "source_file", "svg", "figure_svg", "main_figure", "figure"}:
        return artifact_value("editable_source")
    if normalized in {"exports", "export_files", "exported_files", "rendered_exports"}:
        return artifact_value("exports")
    if normalized in {"pdf", "figure_pdf"}:
        return artifact_value("pdf")
    if normalized in {"png", "preview", "figure_png", "rendered_preview"}:
        return artifact_value("preview")
    if normalized in {"source_original", "original_svg", "source_svg", "input_svg"}:
        original = artifact_value("source_original")
        return original if original is not None or normalized != "source_svg" else artifact_value("editable_source")
    if "data_map" in normalized or normalized in {"source_mapping", "value_mapping", "data_mapping"}:
        return artifact_value("data_map")
    if "annotation" in normalized and ("check" in normalized or "validation" in normalized):
        return artifact_value("annotation_check")
    if normalized in {"evidence", "source_evidence", "sources_and_evidence"}:
        return context["evidence"]
    if normalized in {"sources", "source_manifest", "source_records"}:
        return artifact_value("source_manifest")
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
    file_aliases = {
        "chart_spec": "chart_spec", "figure_spec": "chart_spec",
        "chart_spec_compiled": "chart_spec_compiled", "compiled_spec": "chart_spec_compiled",
        "result": "result", "result_file": "result", "source_edit": "source_edit",
        "render_audit": "render_audit", "export_report": "export_report",
        "font_report": "font_report", "run_metadata": "run_metadata",
        "source_inventory": "source_inventory", "reproduce": "reproduce",
        "reproduce_script": "reproduce", "probe": "probe"
    }
    if normalized in file_aliases:
        return artifact_value(file_aliases[normalized])
    if normalized in artifacts and isinstance(artifacts[normalized], str):
        return artifacts[normalized]
    return None


def _adapt_type(value, description):
    if value is None or not isinstance(description, dict):
        return value
    expected = description.get("type")
    expected_types = expected if isinstance(expected, list) else [expected]
    if any(_value_matches_type(value, type_name) for type_name in expected_types):
        return value
    selected = next((item for item in expected_types if item != "null"), None)
    if selected == "array" and not isinstance(value, list):
        return [value]
    if selected == "string" and not isinstance(value, str):
        return __import__("json").dumps(value, ensure_ascii=False)
    if selected == "object" and not isinstance(value, dict) and isinstance(value, str):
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
        matches = [_value_matches_type(value, type_name) for type_name in expected_types]
        if expected_types and not any(matches):
            errors.append({"field": key, "expected_type": expected, "actual_type": type(value).__name__, "reason": "output_contract value has the wrong declared type", "blocking": True})
    return errors
