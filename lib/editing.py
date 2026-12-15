import io
import json
import re
from collections import Counter, OrderedDict
from pathlib import Path
from xml.etree import ElementTree as ET

from .caseio import _xml_tag as _source_xml_tag
from .normalize import validate_sources
from .util import as_float, quote_cell, sha256_file, sha256_text


def _xml_tag(element):
    # ET.TreeBuilder(insert_comments=True) represents comment tags with a
    # callable, not a string; comments remain nodes but never rendered text.
    if not isinstance(element.tag, str):
        return ""
    return _source_xml_tag(element)


CHECK_IDS = ["axis_labels_and_units", "scale_and_magnitude", "legend_series_alignment", "error_bar_semantics", "significance_annotations", "sample_size"]
TEXT_ONLY_STYLE_ATTRIBUTES = {"font-size", "font-family", "font-weight", "font-style", "letter-spacing", "text-anchor", "fill", "stroke", "stroke-width", "opacity", "fill-opacity", "stroke-opacity"}
TEXT_PLACEMENT_ATTRIBUTES = {"x", "y", "dx", "dy", "rotate", "transform"}
NON_RENDERED_TEXT_CHILDREN = {"title", "desc", "metadata"}

# set_attribute is deliberately limited to presentation. In particular, numeric
# placement values are not scientific operands and must never enter validation_rows.
COMMON_PRESENTATION_ATTRIBUTES = TEXT_ONLY_STYLE_ATTRIBUTES | {
    "font-variant", "font-stretch", "font-size-adjust", "font-kerning",
    "font-feature-settings", "word-spacing", "dominant-baseline",
    "alignment-baseline", "baseline-shift", "direction", "unicode-bidi",
    "writing-mode", "text-decoration", "fill-rule", "stroke-linecap",
    "stroke-linejoin", "stroke-miterlimit", "stroke-dasharray",
    "stroke-dashoffset", "color", "paint-order", "vector-effect",
    "shape-rendering", "text-rendering", "image-rendering", "color-rendering",
    "color-interpolation", "color-interpolation-filters", "clip-path",
    "clip-rule", "mask", "filter", "marker-start", "marker-mid",
    "marker-end", "display", "visibility", "overflow", "mix-blend-mode",
    "isolation", "style"
}
PRESENTATION_ELEMENT_TAGS = {
    "svg", "g", "defs", "symbol", "a", "switch", "path", "rect",
    "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan",
    "textPath", "image", "use", "marker", "pattern", "clipPath", "mask",
    "linearGradient", "radialGradient", "stop", "filter"
}
TAG_PRESENTATION_ATTRIBUTES = {
    "text": TEXT_PLACEMENT_ATTRIBUTES,
    "tspan": TEXT_PLACEMENT_ATTRIBUTES,
    "stop": {"stop-color", "stop-opacity", "offset"},
    "linearGradient": {"spreadMethod"},
    "radialGradient": {"spreadMethod"}
}
TAG_DATA_GEOMETRY_ATTRIBUTES = {
    "svg": {"x", "y", "width", "height", "viewBox", "preserveAspectRatio"},
    "path": {"d", "pathLength"},
    "rect": {"x", "y", "width", "height", "rx", "ry"},
    "circle": {"cx", "cy", "r"},
    "ellipse": {"cx", "cy", "rx", "ry"},
    "line": {"x1", "y1", "x2", "y2"},
    "polyline": {"points"},
    "polygon": {"points"},
    "image": {"x", "y", "width", "height", "preserveAspectRatio"},
    "use": {"x", "y", "width", "height"},
    "foreignObject": {"x", "y", "width", "height"},
    "marker": {"refX", "refY", "markerWidth", "markerHeight", "viewBox"},
    "pattern": {"x", "y", "width", "height", "viewBox", "patternTransform"},
    "linearGradient": {"x1", "y1", "x2", "y2", "gradientTransform"},
    "radialGradient": {"cx", "cy", "r", "fx", "fy", "fr", "gradientTransform"}
}
PROVENANCE_ATTRIBUTES = {
    "data", "value", "raw-value", "raw_value", "source", "source-id",
    "source_id", "source-value", "source_value", "provenance",
    "provenance-id", "provenance_id"
}


def _signature(element):
    return (element.tag, tuple(sorted(element.attrib.items())), element.text, element.tail, tuple(child.attrib.get("id") for child in element))


def _visible_text(element):
    """Return rendered character data without descriptive SVG subtrees."""
    chunks = [element.text or ""]
    for child in element:
        if isinstance(child.tag, str) and _xml_tag(child) not in NON_RENDERED_TEXT_CHILDREN:
            chunks.append(_visible_text(child))
        if child.tail:
            chunks.append(child.tail)
    return "".join(chunks)


def _supported_text_target(element):
    """Check that text replacement cannot orphan a rendered child or tail."""
    if _xml_tag(element) not in {"text", "tspan"}:
        return False
    for child in element:
        if isinstance(child.tag, str) and _xml_tag(child) not in NON_RENDERED_TEXT_CHILDREN:
            return False
        if child.tail and child.tail.strip():
            return False
    return True


def _collect_text(root):
    labels = []
    for element in root.iter():
        if _xml_tag(element) == "text":
            visible = _visible_text(element).strip()
            if visible:
                labels.append(visible)
    return labels


def _safe_presentation_value(value):
    """Permit local paint/filter references but not external URL linking."""
    lowered = value.lower()
    if "javascript:" in lowered or "expression(" in lowered or "@import" in lowered:
        return False
    url_pattern = r"url\(\s*(['\"]?)(.*?)\1\s*\)"
    for match in re.finditer(url_pattern, value, re.IGNORECASE):
        if not match.group(2).strip().startswith("#"):
            return False
    # Any url() token left after removing well-formed local references is malformed.
    residue = re.sub(url_pattern, "", value, flags=re.IGNORECASE)
    return "url(" not in residue.lower()


def _style_declarations_are_presentation(tag, value):
    allowed = (COMMON_PRESENTATION_ATTRIBUTES | TAG_PRESENTATION_ATTRIBUTES.get(tag, set())) - {"style"}
    for declaration in value.split(";"):
        declaration = declaration.strip()
        if not declaration:
            continue
        if ":" not in declaration:
            return False
        name, item_value = declaration.split(":", 1)
        name = name.strip()
        if name not in allowed or name.startswith("--") or not _safe_presentation_value(item_value):
            return False
    return True


def _attribute_policy(element, attribute, value=""):
    """Return (allowed, presentation_only, reason) for one attribute edit."""
    tag = _xml_tag(element)
    local_name = attribute.rsplit("}", 1)[-1] if isinstance(attribute, str) else ""
    lowered = local_name.lower()
    if lowered == "id":
        return False, False, "the stable id attribute cannot be edited"
    if lowered == "viewbox":
        return False, False, "viewBox changes are data/layout geometry and require a separately sourced geometry operation"
    if lowered == "href" or lowered.endswith(":href") or lowered in {"src", "target", "rel"}:
        return False, False, "href and linking attributes are not presentation-only edits"
    if lowered in PROVENANCE_ATTRIBUTES or lowered.startswith(("data-", "data_", "provenance-", "provenance_", "source-", "source_")):
        return False, False, "provenance and data-value attributes cannot be rewritten by set_attribute"
    if attribute in TAG_DATA_GEOMETRY_ATTRIBUTES.get(tag, set()):
        return False, False, "SVG data geometry cannot be changed by set_attribute; a separately sourced geometry operation is required"
    if attribute == "transform" and tag not in {"text", "tspan"}:
        return False, False, "transform on non-text elements can change scientific geometry and is blocked"
    allowed = COMMON_PRESENTATION_ATTRIBUTES | TAG_PRESENTATION_ATTRIBUTES.get(tag, set())
    if tag not in PRESENTATION_ELEMENT_TAGS or attribute not in allowed:
        return False, False, "unknown or unsupported attribute %r for SVG element %r; only explicitly allow-listed presentation attributes are supported" % (attribute, tag)
    if attribute == "style" and not _style_declarations_are_presentation(tag, value):
        return False, False, "style declarations must contain only allow-listed presentation properties for this element"
    if not _safe_presentation_value(value):
        return False, False, "external or malformed URL/CSS values are not allowed in presentation edits"
    return True, True, ""


def _presentation_operation(element, operation):
    if operation.get("op") != "set_attribute":
        return False
    allowed, presentation_only, _ = _attribute_policy(element, operation.get("attribute") or "", str(operation.get("value", "")))
    return allowed and presentation_only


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
    source_ids = [element.attrib["id"] for element in root.iter() if element.attrib.get("id")]
    source_id_counts = Counter(source_ids)
    duplicate_source_ids = sorted(element_id for element_id, count in source_id_counts.items() if count > 1)
    if duplicate_source_ids:
        issues.append({"field": "edit.source_svg", "reason": "source SVG contains duplicate element IDs: %s" % ", ".join(duplicate_source_ids), "blocking": True, "duplicate_ids": duplicate_source_ids})
    before = {element.attrib["id"]: element for element in root.iter() if element.attrib.get("id")}
    original_text = {element.attrib["id"]: _visible_text(element).strip() for element in root.iter() if _xml_tag(element) in {"text", "tspan"} and element.attrib.get("id")}
    parent_elements = {child: parent for parent in root.iter() for child in parent}
    text_roots = [element for element in root.iter() if _xml_tag(element) == "text"]

    def text_root(element):
        cursor = element if _xml_tag(element) == "text" else parent_elements.get(element)
        while cursor is not None:
            if _xml_tag(cursor) == "text":
                return cursor
            cursor = parent_elements.get(cursor)
        return None

    parent_text_ids = {}
    for element in root.iter():
        container = text_root(element)
        if container is not None and container is not element and element.attrib.get("id"):
            parent_text_ids[element.attrib["id"]] = container.attrib.get("id")

    source_sha256 = sha256_file(source_path)
    signatures = {id(element): _signature(element) for element in root.iter()}
    original_count = len(list(root.iter()))
    original_raster_image_count = sum(1 for element in root.iter() if _xml_tag(element) == "image")
    operations = edit.get("operations") or []
    if not operations:
        issues.append({"field": "edit.operations", "reason": "at least one explicit operation is required", "blocking": True})
    changes = []
    touched = set()
    applied_operation_indices = set()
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
            if not _supported_text_target(element):
                issues.append({"field": "edit.operations[%d]" % index, "reason": "set_text requires a text/tspan target without rendered children or rendered child-tail text; edit a leaf tspan explicitly and preserve descriptive title/desc/metadata subtrees unchanged", "blocking": True})
                continue
            old, new = element.text or "", str(operation.get("text", ""))
            element.text = new
            attribute = "text"
        elif op == "set_attribute":
            attribute = operation.get("attribute")
            if not attribute:
                issues.append({"field": "edit.operations[%d].attribute" % index, "reason": "attribute must be explicit", "blocking": True})
                continue
            new = str(operation.get("value", ""))
            allowed, presentation_only, reason = _attribute_policy(element, attribute, new)
            if not allowed:
                issues.append({"field": "edit.operations[%d].attribute" % index, "reason": reason, "blocking": True, "attribute": attribute, "element_id": element_id})
                continue
            old = element.attrib.get(attribute, "")
            element.set(attribute, new)
        else:
            issues.append({"field": "edit.operations[%d].op" % index, "reason": "unsupported operation: %s" % op, "blocking": True})
            continue
        touched.add(element_id)
        applied_operation_indices.add(index)
        if op == "set_text":
            final_text_edits[element_id] = operation
        source = operation.get("source") or {}
        if op == "set_text" and source:
            if as_float(new) is not None:
                validation_row = {"y": as_float(new), "source": source}
            else:
                validation_row = {"y": 0, "source": dict(source, transformation={"operation": "non_numeric_label_edit"})}
            if "x_raw" in source:
                validation_row["x"] = source["x_raw"]
            validation_rows.append(validation_row)
        elif op == "set_text" and as_float(new) is not None:
            issues.append({"field": "edit.operations[%d].source" % index, "reason": "scientific numeric edit requires table/column/row/raw_value source", "blocking": True})
        changes.append({"file": "figure.svg", "element_id": element_id, "attribute": attribute, "old": old, "new": new, "reason": operation.get("reason") or "explicit requested edit", "source": source})
    if validation_rows:
        validation_spec = {"panels": [{"panel_id": "edit", "series": [{"name": "edit", "rows": validation_rows}]}]}
        source_issues, evidence = validate_sources(validation_spec, tables)
        issues.extend(source_issues)
    else:
        evidence = []
    def preserved_entry(element):
        element_id = element.attrib.get("id")
        visible_text = _visible_text(element).strip()
        numeric = as_float(visible_text)
        if not element_id or numeric is None or original_text.get(element_id) != visible_text:
            return None
        source = {"file": source_value, "table": "source_original.svg", "row": element_id, "column": "SVG text content", "raw_value": visible_text, "sha256": source_sha256, "verification": "unchanged_source_text_exact_match"}
        entry = {
            "mark": element_id, "mark_type": "source_preserved_numeric_text", "panel": "edit",
            "file": source_value, "table": source["table"], "column": source["column"], "row": element_id,
            "value": numeric, "raw_value": source["raw_value"], "display_value": visible_text,
            "source": source, "source_sha256": source_sha256,
            "source_key": "%s|%s|%s|%s" % (source_value, source["table"], element_id, source["column"]),
            "preserved_unchanged": True
        }
        if parent_text_ids.get(element_id):
            entry["text_container"] = parent_text_ids[element_id]
        return entry

    # An unchanged complete parent number takes precedence over its child fragments.
    # A text edit anywhere in that parent instead requires the explicit child mapping.
    preserved_numeric = OrderedDict()
    claimed_elements = set()
    for text_element in text_roots:
        element_id = text_element.attrib.get("id")
        has_text_edit = any(child.attrib.get("id") in final_text_edits for child in text_element.iter())
        entry = preserved_entry(text_element) if element_id and not has_text_edit else None
        if entry is not None:
            preserved_numeric[element_id] = entry
            claimed_elements.update(text_element.iter())

    # If there is no complete stable parent anchor, retain numeric leaf tspans without
    # demanding an additional ID on their ancestor or duplicating the same rendered value.
    for element in root.iter():
        if element in claimed_elements or not _supported_text_target(element):
            continue
        element_id = element.attrib.get("id")
        if not element_id or element_id in final_text_edits:
            continue
        entry = preserved_entry(element)
        if entry is not None:
            preserved_numeric[element_id] = entry

    # Removing neighboring text must not promote an unchanged fragment into a newly
    # composed complete number without an explicit edit of that complete number.
    anchored_roots = set()
    invalid_roots = set()
    for container in text_roots:
        edits = [element_id for element_id in final_text_edits if element_id in before and before[element_id] in set(container.iter())]
        numeric_edits = [element_id for element_id in edits if as_float(_visible_text(before[element_id]).strip()) is not None]
        parent_numeric = as_float(_visible_text(container).strip())
        if numeric_edits and parent_numeric is None:
            invalid_roots.add(container)
            issues.append({"field": "edit.source_data_map", "reason": "a sourced numeric edit cannot resolve to one complete numeric value in the final visible value of this compound parent label: container %s = %s" % (container.attrib.get("id"), _visible_text(container).strip()), "blocking": True})
            continue
        if parent_numeric is None or not edits:
            continue
        if len(numeric_edits) == 1 and as_float(_visible_text(before[numeric_edits[0]]).strip()) == parent_numeric:
            continue
        for element_id, entry in list(preserved_numeric.items()):
            if text_root(before[element_id]) is container:
                del preserved_numeric[element_id]
        invalid_roots.add(container)
        issues.append({"field": "edit.source_data_map", "reason": "the final visible value is a newly composed numeric parent, but unchanged sibling fragments or presentation-only operations cannot source it: container %s = %s" % (container.attrib.get("id"), _visible_text(container).strip()), "blocking": True})

    # A descendant edit changes its enclosing text as well. Only a single sourced leaf
    # representing the complete numeric parent may anchor a changed numeric parent.
    for element_id, entry in preserved_numeric.items():
        container = text_root(before[element_id])
        if container is None:
            continue
        parent_numeric = as_float(_visible_text(container).strip())
        if parent_numeric is None:
            continue
        if parent_numeric == entry["value"]:
            anchored_roots.add(container)
        else:
            invalid_roots.add(container)
            issues.append({"field": "edit.source_data_map", "reason": "rendered numeric fragments require an unchanged source anchor or explicit text edit for the complete number: container %s = %s" % (container.attrib.get("id"), _visible_text(container).strip()), "blocking": True})

    for container in text_roots:
        numeric_edits = [element_id for element_id in final_text_edits if element_id in before and before[element_id] in set(container.iter()) and as_float(_visible_text(before[element_id]).strip()) is not None]
        parent_numeric = as_float(_visible_text(container).strip())
        if not numeric_edits or parent_numeric is None or container in anchored_roots or container in invalid_roots:
            continue
        if len(numeric_edits) == 1 and as_float(_visible_text(before[numeric_edits[0]]).strip()) == parent_numeric:
            anchored_roots.add(container)
        else:
            invalid_roots.add(container)
            issues.append({"field": "edit.source_data_map", "reason": "numeric leaf edits must leave the full visible parent equal to one sourced numeric value; use a leaf containing the complete number: container %s = %s" % (container.attrib.get("id"), _visible_text(container).strip()), "blocking": True})

    for container in text_roots:
        visible_text = _visible_text(container).strip()
        if as_float(visible_text) is not None and container not in anchored_roots and container not in invalid_roots:
            issues.append({"field": "edit.source_data_map", "reason": "numeric SVG text lacks a stable source element ID or a sourced complete-number edit: element %s = %s" % (container.attrib.get("id"), visible_text), "blocking": True})
    grouped = OrderedDict()
    for index, operation in enumerate(operations, 1):
        element_id = operation.get("element_id")
        if index not in applied_operation_indices:
            continue
        grouped.setdefault(element_id, []).append((index, operation))
    # When only a leaf's presentation changes while its parent remains the complete
    # unchanged number, retain the whole-parent scientific anchor on that styled leaf.
    for child_id, parent_id in parent_text_ids.items():
        if child_id not in grouped or parent_id not in preserved_numeric:
            continue
        if all(_presentation_operation(before[child_id], operation) for _, operation in grouped[child_id]):
            entry = preserved_numeric.pop(parent_id)
            entry["mark"] = child_id
            entry["text_container"] = parent_id
            entry["presentation_only"] = True
            preserved_numeric[child_id] = entry
    marks = []
    for element_id, items in grouped.items():
        text_items = [(index, operation) for index, operation in items if operation.get("op") == "set_text"]
        style_only = bool(items) and all(_presentation_operation(before[element_id], operation) for _, operation in items)
        source_items = text_items[-1:] if text_items else items
        sources = [operation.get("source") for _, operation in source_items if operation.get("source")]
        source = sources[-1] if sources else {}
        actual_display = _visible_text(before[element_id]).strip() if _xml_tag(before[element_id]) in {"text", "tspan"} else None
        if text_items:
            display = actual_display
            value = as_float(display) if as_float(display) is not None else (display if display else None)
        elif style_only:
            display = actual_display
            value = None
        else:
            display = items[-1][1].get("value")
            value = as_float(display) if as_float(display) is not None else display
        marks.append({
            "mark": element_id, "mark_type": "source_preserving_svg_edit", "panel": "edit",
            "presentation_only": style_only, "text_container": parent_text_ids.get(element_id),
            "table": source.get("table"), "column": source.get("column"), "row": source.get("row"),
            "value": value, "raw_value": None if style_only else source.get("raw_value"), "source": {} if style_only else source,
            "style_sources": sources if style_only else [],
            "display_value": quote_cell(display), "changes": [change for change in changes if change["element_id"] == element_id],
            "source_key": "%s|%s|%s" % (source.get("table", "source_svg"), source.get("row", element_id), source.get("column", "edit"))
        })
    for element_id, entry in preserved_numeric.items():
        if element_id not in grouped:
            marks.append(entry)
        elif all(_presentation_operation(before[element_id], operation) for _, operation in grouped[element_id]):
            styled_sources = [operation.get("source") for _, operation in grouped[element_id] if operation.get("source")]
            entry["changes"] = [change for change in changes if change["element_id"] == element_id]
            entry["presentation_only"] = True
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
        "numeric_display_policy": "Unchanged complete numeric text is mapped by source SVG hash and its actual element ID, with complete-parent anchors preferred over duplicate child fragments; numeric leaf tspans are supported with this same source anchor when unchanged. Changed numeric text requires table/column/row/raw_value. Every numeric text edit must resolve to the same complete numeric value in its rendered parent; compound non-numeric labels and style-only sibling fragments cannot authorize a newly composed number. Descriptive title/desc/metadata subtrees are preserved but excluded from rendered numeric analysis; child tails remain rendered text. Style-only edits preserve numeric provenance, and mixed text/style operations derive display from actual final target text rather than from a style value. Text/tspan placement and all other allow-listed set_attribute operations are presentation-only and never scientific operands. Data geometry, linking, IDs, viewBox and provenance attributes are blocked. No pixel estimation or scientific recalculation."
    }
    after_ids = [element.attrib["id"] for element in root.iter() if element.attrib.get("id")]
    after_raster_image_count = sum(1 for element in root.iter() if _xml_tag(element) == "image")
    unchanged_ok = all(_signature(element) == signatures[id(element)] for element in root.iter() if element.attrib.get("id") not in touched)
    source_preservation = "pass" if unchanged_ok and len(list(root.iter())) == original_count and after_raster_image_count == original_raster_image_count else "fail"
    all_ids_unique = len(after_ids) == len(set(after_ids)) and not duplicate_source_ids
    text_editable = bool(_collect_text(root))
    expected_data_ids = [entry["mark"] for entry in marks]
    missing_data_ids = [element_id for element_id in expected_data_ids if element_id not in after_ids]
    blocking_issues = [issue for issue in issues if issue.get("blocking")]
    svg = ET.tostring(root, encoding="utf-8", xml_declaration=True).decode("utf-8") + "\n"
    audit = {
        "xml_parse": "pass", "source_preservation": source_preservation,
        "original_element_count": original_count, "edited_element_count": len(list(root.iter())),
        "original_ids": sorted(before), "result_ids": sorted(after_ids), "changed_element_ids": sorted(touched),
        "duplicate_source_ids": duplicate_source_ids, "unchanged_direct_signatures_preserved": unchanged_ok,
        "expected_data_ids": expected_data_ids, "actual_id_count": sum(1 for element_id in expected_data_ids if element_id in after_ids),
        "expected_count": len(marks), "actual_missing_data_ids": missing_data_ids,
        "all_ids_unique": all_ids_unique, "text_editable": text_editable,
        "allowed_raster_image_count": original_raster_image_count, "raster_image_count": after_raster_image_count,
        "unexpected_data_ids": [], "text_element_count": len(_collect_text(root)),
        "blocking_issue_count": len(blocking_issues),
        "status": "pass" if source_preservation == "pass" and all_ids_unique and text_editable and not blocking_issues and not missing_data_ids and len(expected_data_ids) == sum(1 for element_id in expected_data_ids if element_id in after_ids) else "fail"
    }
    edit_record = {"source_svg": str(source_path), "source_sha256": source_sha256, "result_sha256": sha256_text(svg), "operation_count": len(changes), "preserved_numeric_text_count": sum(1 for entry in marks if entry["mark_type"] == "source_preserved_numeric_text"), "allowed_raster_image_count": original_raster_image_count, "annotation_review": _edit_annotation_report(edit)}
    return svg, data_map, changes, evidence, {"render_audit": audit, "annotation": _edit_annotation_report(edit), "edit_record": edit_record}, issues
