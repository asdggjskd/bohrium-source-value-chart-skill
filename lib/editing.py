import io
import json
from collections import OrderedDict
from pathlib import Path
from xml.etree import ElementTree as ET

from .caseio import _xml_tag
from .normalize import validate_sources
from .util import as_float, quote_cell, sha256_file, sha256_text

CHECK_IDS = ["axis_labels_and_units", "scale_and_magnitude", "legend_series_alignment", "error_bar_semantics", "significance_annotations", "sample_size"]
TEXT_ONLY_STYLE_ATTRIBUTES = {"font-size", "font-family", "font-weight", "font-style", "letter-spacing", "text-anchor", "fill", "stroke", "stroke-width", "opacity", "fill-opacity", "stroke-opacity"}
NON_RENDERED_TEXT_CHILDREN = {"title", "desc", "metadata"}


def _signature(element):
    return (element.tag, tuple(sorted(element.attrib.items())), element.text, element.tail, tuple(child.attrib.get("id") for child in element))


def _visible_text(element):
    chunks = [element.text or ""]
    for child in element:
        if isinstance(child.tag, str) and _xml_tag(child) not in NON_RENDERED_TEXT_CHILDREN:
            chunks.append(_visible_text(child))
        if child.tail:
            chunks.append(child.tail)
    return "".join(chunks)


def _collect_text(root):
    labels = []
    for element in root.iter():
        if _xml_tag(element) in {"text", "tspan"}:
            visible = _visible_text(element).strip()
            if visible:
                labels.append(visible)
    return labels


def edit_labels(spec, case_dir):
    edit = spec.get("edit", {})
    source = Path(edit.get("source_svg", ""))
    if not source.is_absolute():
        source = Path(case_dir) / source
    try:
        root = ET.parse(str(source)).getroot()
        values = _collect_text(root)
    except Exception:
        values = []
    for operation in edit.get("operations", []):
        values.extend([operation.get("text"), operation.get("value")])
    return [value for value in values if value]


def _edit_annotation_report(edit):
    review = edit.get("annotation_review") or {}
    checks = []
    for check_id in CHECK_IDS:
        item = review.get(check_id)
        passed = isinstance(item, dict) and item.get("result") == "pass" and bool(item.get("evidence"))
        checks.append({
            "check": check_id,
            "result": "pass" if passed else "fail",
            "applicable": item.get("applicable", True) if isinstance(item, dict) else True,
            "detail": item.get("detail") if passed else "Explicit post-edit annotation review with evidence is required for this check",
            "evidence": item.get("evidence") if isinstance(item, dict) else []
        })
    return {"schema": "source-value-chart-annotation-check/v1", "checks": checks, "all_pass": all(item["result"] == "pass" for item in checks)}


def perform_svg_edit(spec, case_dir, tables):
    issues = []
    edit = spec.get("edit") or {}
    source_value = edit.get("source_svg")
    if not source_value:
        return None, None, [], [], {}, [{"field": "edit.source_svg", "reason": "source SVG path is required", "blocking": True}]
    source_path = Path(source_value)
    if not source_path.is_absolute():
        source_path = Path(case_dir) / source_path
    if not source_path.is_file() or source_path.suffix.lower() != ".svg":
        return None, None, [], [], {}, [{"field": "edit.source_svg", "reason": "source SVG does not exist or is not .svg: %s" % source_value, "blocking": True}]
    try:
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        tree = ET.parse(str(source_path), parser=parser)
        root = tree.getroot()
    except Exception as exc:
        return None, None, [], [], {}, [{"field": "edit.source_svg", "reason": "XML parsing failed: %s" % exc, "blocking": True}]
    for event, namespace in ET.iterparse(io.StringIO(source_path.read_text(encoding="utf-8")), events=("start-ns",)):
        prefix, uri = namespace
        try:
            ET.register_namespace(prefix, uri)
        except ValueError:
            pass
    before = {element.attrib["id"]: element for element in root.iter() if element.attrib.get("id")}
    original_text = {element.attrib["id"]: _visible_text(element).strip() for element in root.iter() if _xml_tag(element) == "text" and element.attrib.get("id")}
    source_sha256 = sha256_file(source_path)
    parent_text_ids = {child.attrib["id"]: parent.attrib.get("id") for parent in root.iter() if _xml_tag(parent) == "text" for child in parent.iter() if child is not parent and _xml_tag(child) == "tspan" and child.attrib.get("id")}
    signatures = {id(element): _signature(element) for element in root.iter()}
    original_count = len(list(root.iter()))
    operations = edit.get("operations") or []
    if not operations:
        issues.append({"field": "edit.operations", "reason": "at least one explicit operation is required", "blocking": True})
    changes = []
    touched = set()
    final_text_edits = {}
    validation_rows = []
    for index, operation in enumerate(operations, 1):
        element_id = operation.get("element_id")
        matches = [element for element in root.iter() if element.attrib.get("id") == element_id]
        if len(matches) != 1:
            issues.append({"field": "edit.operations[%d].element_id" % index, "reason": "element ID absent or not unique: %s" % element_id, "blocking": True})
            continue
        element = matches[0]
        op = operation.get("op")
        if op == "set_text":
            target_tag = _xml_tag(element)
            if target_tag not in {"text", "tspan"}:
                issues.append({"field": "edit.operations[%d]" % index, "reason": "set_text target must be an SVG text element or a leaf tspan", "blocking": True})
                continue
            if target_tag == "text" and any(isinstance(child.tag, str) and _xml_tag(child) not in NON_RENDERED_TEXT_CHILDREN for child in element):
                has_tspan = any(_xml_tag(child) == "tspan" for child in element)
                reason = "nested tspan text is not partially overwritten; target a leaf tspan explicitly or supply a non-nested text element" if has_tspan else "nested rendered text is not partially overwritten; target a leaf element explicitly or supply a non-nested text element"
                issues.append({"field": "edit.operations[%d]" % index, "reason": reason, "blocking": True})
                continue
            if target_tag == "text" and any(child.tail and child.tail.strip() for child in element):
                issues.append({"field": "edit.operations[%d]" % index, "reason": "rendered tail text follows a nested SVG child; edit a childless leaf text element or supply an isolated numeric text element", "blocking": True})
                continue
            if target_tag == "tspan" and list(element):
                issues.append({"field": "edit.operations[%d]" % index, "reason": "set_text on tspan requires a leaf element without nested children", "blocking": True})
                continue
            old, new = element.text or "", str(operation.get("text", ""))
            element.text = new
            attribute = "text"
        elif op == "set_attribute":
            attribute = operation.get("attribute")
            if not attribute or attribute == "id":
                issues.append({"field": "edit.operations[%d].attribute" % index, "reason": "attribute must be explicit and cannot replace the stable id", "blocking": True})
                continue
            old = element.attrib.get(attribute, "")
            new = str(operation.get("value", ""))
            element.set(attribute, new)
        else:
            issues.append({"field": "edit.operations[%d].op" % index, "reason": "unsupported operation: %s" % op, "blocking": True})
            continue
        touched.add(element_id)
        source = operation.get("source") or {}
        if op == "set_text":
            final_text_edits[element_id] = operation
        if source:
            if as_float(new) is not None:
                validation_rows.append({"y": as_float(new), "source": source})
            else:
                validation_rows.append({"y": 0, "source": dict(source, transformation={"operation": "non_numeric_label_edit"})})
        elif as_float(new) is not None and attribute not in {"font-size", "stroke-width", "opacity", "fill-opacity", "stroke-opacity"}:
            issues.append({"field": "edit.operations[%d].source" % index, "reason": "scientific numeric edit requires table/column/row/raw_value source", "blocking": True})
        changes.append({"file": "figure.svg", "element_id": element_id, "attribute": attribute, "old": old, "new": new, "reason": operation.get("reason") or "explicit requested edit", "source": source})
    numeric_text_edits = {element_id: as_float(operation.get("text")) for element_id, operation in final_text_edits.items() if operation.get("source") and as_float(operation.get("text")) is not None}
    if validation_rows:
        validation_spec = {"panels": [{"panel_id": "edit", "series": [{"name": "edit", "rows": validation_rows}]}]}
        source_issues, evidence = validate_sources(validation_spec, tables)
        issues.extend(source_issues)
    else:
        evidence = []
    preserved_numeric = OrderedDict()
    for text_element in (element for element in root.iter() if _xml_tag(element) == "text"):
        visible_text = _visible_text(text_element).strip()
        element_id = text_element.attrib.get("id")
        numeric = as_float(visible_text)
        linked_values = [numeric_text_edits[child.attrib["id"]] for child in text_element.iter() if _xml_tag(child) == "tspan" and child.attrib.get("id") in numeric_text_edits]
        if linked_values:
            if len(linked_values) != 1 or linked_values[0] != numeric:
                issues.append({"field": "edit.source_data_map", "reason": "numeric leaf-tspan edit must yield exactly its sourced value in the complete parent text: element %s = %s" % (element_id, visible_text), "blocking": True})
            continue
        if numeric is None:
            if element_id in numeric_text_edits:
                issues.append({"field": "edit.source_data_map", "reason": "sourced numeric text edit must yield the same value in the complete visible parent text: element %s = %s" % (element_id, visible_text), "blocking": True})
            continue
        if element_id and original_text.get(element_id) == visible_text:
            source = {"file": source_value, "table": "source_original.svg", "row": element_id, "column": "SVG text content", "raw_value": visible_text, "sha256": source_sha256, "verification": "unchanged_source_text_exact_match"}
            preserved_numeric[element_id] = {
                "mark": element_id, "mark_type": "source_preserved_numeric_text", "panel": "edit",
                "file": source_value, "table": source["table"], "column": source["column"], "row": element_id,
                "value": numeric, "raw_value": source["raw_value"], "display_value": visible_text,
                "source": source, "source_sha256": source_sha256,
                "source_key": "%s|%s|%s|%s" % (source_value, source["table"], element_id, source["column"]),
                "preserved_unchanged": True
            }
        elif numeric_text_edits.get(element_id) != numeric:
            issues.append({"field": "edit.source_data_map", "reason": "changed numeric SVG text lacks a validated text edit matching its final visible value: element %s = %s" % (element_id, visible_text), "blocking": True})
    grouped = OrderedDict()
    for index, operation in enumerate(operations, 1):
        element_id = operation.get("element_id")
        if element_id not in touched:
            continue
        grouped.setdefault(element_id, []).append((index, operation))
    for child_id, parent_id in parent_text_ids.items():
        if child_id not in grouped or parent_id not in preserved_numeric:
            continue
        if all(operation.get("op") == "set_attribute" and operation.get("attribute") in TEXT_ONLY_STYLE_ATTRIBUTES for _, operation in grouped[child_id]):
            entry = preserved_numeric.pop(parent_id)
            entry["mark"] = child_id
            entry["text_container"] = parent_id
            preserved_numeric[child_id] = entry
    final_text_by_id = {element.attrib.get("id"): _visible_text(element).strip() for element in root.iter() if _xml_tag(element) in {"text", "tspan"} and element.attrib.get("id")}
    marks = []
    for element_id, items in grouped.items():
        text_items = [(index, operation) for index, operation in items if operation.get("op") == "set_text"]
        style_only = bool(items) and all(operation.get("op") == "set_attribute" and operation.get("attribute") in TEXT_ONLY_STYLE_ATTRIBUTES for _, operation in items)
        source_items = text_items[-1:] if text_items else items
        sources = [operation.get("source") for _, operation in source_items if operation.get("source")]
        source = sources[-1] if sources else {}
        if text_items:
            display = final_text_by_id.get(element_id, items[-1][1].get("text"))
            value = as_float(display) if as_float(display) is not None else (display if display else None)
        elif style_only:
            display = final_text_by_id.get(element_id, items[-1][1].get("value", ""))
            value = None
        else:
            display = items[-1][1].get("value")
            value = as_float(display) if as_float(display) is not None else display
        marks.append({
            "mark": element_id, "mark_type": "source_preserving_svg_edit", "presentation_only": style_only,
            "panel": "edit", "text_container": parent_text_ids.get(element_id),
            "table": source.get("table"), "column": source.get("column"), "row": source.get("row"),
            "value": value, "raw_value": None if style_only else source.get("raw_value"), "source": {} if style_only else source,
            "style_sources": sources if style_only else [],
            "display_value": quote_cell(display), "changes": [change for change in changes if change["element_id"] == element_id],
            "source_key": "%s|%s|%s" % (source.get("table", "source_svg"), source.get("row", element_id), source.get("column", "edit"))
        })
    for element_id, entry in preserved_numeric.items():
        if element_id not in grouped:
            marks.append(entry)
        elif all(operation.get("op") == "set_attribute" and operation.get("attribute") in TEXT_ONLY_STYLE_ATTRIBUTES for _, operation in grouped[element_id]):
            styled_sources = [operation.get("source") for _, operation in grouped[element_id] if operation.get("source")]
            entry["changes"] = [change for change in changes if change["element_id"] == element_id]
            if styled_sources:
                entry["style_sources"] = styled_sources
            marks = [existing for existing in marks if existing["mark"] != element_id]
            marks.append(entry)
    source_index = OrderedDict()
    for entry in marks:
        source_index.setdefault(entry["source_key"], []).append(entry["mark"])
    data_map = {
        "schema": "source-value-chart-data-map/v1", "case_id": spec.get("case_id"), "edit_mode": True,
        "source_svg_sha256": source_sha256, "marks": marks, "auxiliary_marks": [], "panels": [],
        "source_to_marks": source_index, "mark_to_source": {entry["mark"]: [entry["source_key"]] for entry in marks},
        "counts": {"primary": len(marks), "auxiliary": 0, "total_data_bearing": sum(1 for entry in marks if entry.get("value") is not None or entry.get("raw_value") is not None), "source_preserved_numeric_text": sum(1 for entry in marks if entry["mark_type"] == "source_preserved_numeric_text")},
        "numeric_display_policy": "Unchanged numeric SVG text is preserved verbatim and mapped by source hash/element ID; edited numeric text requires explicit table/row/column operands; no pixel estimation or recalculation; SVG title, desc and metadata are preserved but excluded from visible numeric text; sourced numeric edits must leave the complete visible parent text equal to the sourced value; non-whitespace rendered tail text blocks whole-parent text replacement"
    }
    after_ids = [element.attrib["id"] for element in root.iter() if element.attrib.get("id")]
    unchanged_ok = all(_signature(element) == signatures[id(element)] for element in root.iter() if element.attrib.get("id") not in touched)
    svg = ET.tostring(root, encoding="utf-8", xml_declaration=True).decode("utf-8") + "\n"
    audit = {
        "xml_parse": "pass", "source_preservation": "pass" if unchanged_ok and len(list(root.iter())) == original_count else "fail",
        "original_element_count": original_count, "edited_element_count": len(list(root.iter())),
        "original_ids": sorted(before), "result_ids": sorted(after_ids), "changed_element_ids": sorted(touched),
        "unchanged_direct_signatures_preserved": unchanged_ok,
        "expected_data_ids": [entry["mark"] for entry in marks], "actual_id_count": sum(1 for entry in marks if entry["mark"] in after_ids),
        "expected_count": len(marks), "actual_missing_data_ids": [entry["mark"] for entry in marks if entry["mark"] not in after_ids],
        "all_ids_unique": len(after_ids) == len(set(after_ids)), "text_editable": bool(_collect_text(root)),
        "unexpected_data_ids": [], "text_element_count": len(_collect_text(root)),
        "status": "pass" if unchanged_ok and not issues and all(entry["mark"] in after_ids for entry in marks) else "fail"
    }
    edit_record = {"source_svg": str(source_path), "source_sha256": source_sha256, "result_sha256": sha256_text(svg), "operation_count": len(changes), "preserved_numeric_text_count": sum(1 for entry in marks if entry["mark_type"] == "source_preserved_numeric_text"), "annotation_review": _edit_annotation_report(edit)}
    return svg, data_map, changes, evidence, {"render_audit": audit, "annotation": _edit_annotation_report(edit), "edit_record": edit_record}, issues
