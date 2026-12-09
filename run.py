#!/usr/bin/env python3
import argparse
import json
import shlex
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.caseio import case_identifier, find_contract, load_case, load_tables, probe_environment, source_manifest
from lib.export import export_figure
from lib.editing import edit_labels, perform_svg_edit
from lib.fonts import select_font
from lib.mapping import build_data_map
from lib.normalize import compile_spec, infer_spec, prepare_spec
from lib.render import render_figure
from lib.util import deep_merge, read_json, sha256_file, write_json, write_text
from lib.verify import annotation_checks, apply_contract, contract_missing_fields, contract_type_errors, independent_svg_audit, initial_result, synchronize_status, verification_records


def _labels(spec):
    values = [spec.get("title"), spec.get("caption")]
    for panel in spec.get("panels", []):
        values.extend([panel.get("title"), panel.get("x_label"), panel.get("y_label"), panel.get("x_unit"), panel.get("y_unit"), panel.get("significance_meaning"), panel.get("box_method")])
        for series in panel.get("series", []):
            values.append(series.get("name"))
            for row in series.get("rows", []):
                if not isinstance(row.get("x"), (int, float)):
                    values.append(row.get("x"))
                if row.get("significance"):
                    values.append(row.get("significance"))
    return [value for value in values if value not in (None, "")]


def _blocking_reasons(missing):
    return [item for item in missing if item.get("blocking", True)]


def _reproduce_command(case_path, out):
    return "#!/bin/sh\nset -eu\npython3 %s --case %s --out %s --spec %s\n" % (
        shlex.quote(str(ROOT / "run.py")), shlex.quote(str(Path(case_path).resolve())),
        shlex.quote(str(out)), shlex.quote(str(out / "chart_spec.compiled.json")))


def run(case_path, out_dir, spec_path=None):
    provided_spec, spec_read_error = None, None
    if spec_path:
        try:
            provided_spec = read_json(spec_path)
        except Exception as exc:
            spec_read_error = str(exc)
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    managed_names = ["result.json", "probe.json", "figure.svg", "figure.pdf", "figure.png", "source_original.svg", "data_map.json", "annotation_check.json", "chart_spec.json", "chart_spec.compiled.json", "render_audit.json", "verification.json", "export_report.json", "font_report.json", "source_manifest.json", "source_inventory.json", "source_edit.json", "run_metadata.json", "evidence.json", "reproduce.sh"]
    for name in managed_names:
        target = out / name
        if target.is_file():
            target.unlink()
    probe = probe_environment()
    write_json(out / "probe.json", probe)
    case, contract = {}, None
    case_id = "missing_information"
    result = initial_result(case_id, contract)
    write_json(out / "result.json", result)
    try:
        if spec_read_error:
            raise ValueError("Cannot read reviewed specification: %s" % spec_read_error)
        case, task_text, task_path = load_case(case_path)
        case_id = case_identifier(case)
        contract = find_contract(case)
        result = initial_result(case_id, contract)
        missing = []
        if case_id == "missing_information":
            missing.append({"field": "case_id", "reason": "required input identifier missing", "blocking": True})
        if contract is None:
            missing.append({"field": "output_contract", "reason": "case has no output_contract/contract/contracts; root fields cannot be inferred safely", "blocking": True})
        elif not isinstance(contract, (dict, list)):
            missing.append({"field": "output_contract", "reason": "output_contract must be an object or field array, not %s" % type(contract).__name__, "blocking": True})
            contract = None
        parse_notes = []
        if task_path:
            parse_notes.append("Task read: %s" % task_path)
        else:
            parse_notes.append("task.md not present beside case or at /input/task.md; only explicit case fields used")
        result["missing_information"] = missing
        result["parse"] = {"status": "ok", "notes": parse_notes}
        write_json(out / "result.json", result)

        manifest = source_manifest(case_path, case, excluded_paths=[out])
        write_json(out / "source_manifest.json", {"case_id": case_id, "case_sha256": sha256_file(case_path), "sources": manifest})
        table_notes = []
        tables = load_tables(case_path, case, manifest, table_notes)
        parse_notes.extend(table_notes)
        result["parse"]["notes"] = parse_notes
        if any("Failed to parse" in note for note in table_notes):
            result["parse"]["status"] = "partial"
        write_json(out / "source_inventory.json", {"tables": [{"name": table["name"], "file": table["file"], "columns": table["columns"], "row_count": len(table["rows"])} for table in tables], "notes": table_notes})

        if spec_path:
            raw_spec = provided_spec
            inference_issues, inference_notes = [], []
        else:
            raw_spec, inference_issues, inference_notes = infer_spec(case, tables, task_text)
        if not isinstance(raw_spec, dict):
            raise ValueError("chart specification must be a JSON object")
        raw_snapshot = raw_spec.get("input_spec") if raw_spec.get("compilation_status") == "compiled" and isinstance(raw_spec.get("input_spec"), dict) else raw_spec
        input_spec = prepare_spec(raw_snapshot, case_id, confirmed=bool(spec_path))
        spec, compile_issues, evidence = compile_spec(raw_spec, case_id, tables, confirmed=bool(spec_path), manifest=manifest)
        missing.extend(inference_issues)
        missing.extend(compile_issues)
        if spec.get("review_status") == "inferred_requires_confirmation":
            missing.append({"field": "chart_spec.review_status", "reason": "chart type/columns were inferred rather than explicitly requested; inspect and rerun with --spec to confirm scientific interpretation", "blocking": False})
        for note in inference_notes:
            result["uncertainty"].append(note)

        default_style = read_json(ROOT / "templates" / "style.json")
        spec["style"] = deep_merge(default_style, spec.get("style", {}))
        input_spec["style"] = json.loads(json.dumps(spec["style"], ensure_ascii=False))
        spec["input_spec"] = json.loads(json.dumps(input_spec, ensure_ascii=False))
        export_dpi = int(spec["style"].get("export", {}).get("png_dpi", 200))
        write_json(out / "chart_spec.json", input_spec)
        write_json(out / "chart_spec.compiled.json", spec)
        result["missing_information"] = missing
        result["parse"]["notes"] = parse_notes
        write_json(out / "evidence.json", evidence)
        result["evidence"] = evidence
        write_json(out / "result.json", result)

        if missing and _blocking_reasons(missing):
            result["verification"] = [{"check": "source and specification validation", "result": "fail", "detail": _blocking_reasons(missing)}]
            synchronize_status(result, contract, "blocked")
            apply_contract(result, contract, {"case_id": case_id, "artifacts": {}, "evidence": evidence, "verification": result["verification"], "change_log": [], "missing_information": missing, "uncertainty": result["uncertainty"], "case_status": "blocked"})
            synchronize_status(result, contract, "blocked")
            write_json(out / "result.json", result)
            return result

        if spec.get("edit") and not spec.get("panels"):
            font_report = select_font(_labels(spec) + edit_labels(spec, Path(case_path).resolve().parent), spec.get("style"))
            write_json(out / "font_report.json", font_report)
            if font_report.get("substitution"):
                result["uncertainty"].append("Font substitution: %s -> %s" % (font_report["requested"], font_report["selected"]))
            if font_report.get("status") == "fail":
                missing.append({"field": "font", "reason": "edited SVG contains glyphs unavailable in installed fonts; no result emitted", "blocking": True})
            svg_text, data_map, changes, edit_evidence, edit_reports, edit_issues = perform_svg_edit(spec, Path(case_path).resolve().parent, tables)
            missing.extend(edit_issues)
            evidence.extend(edit_evidence)
            if not svg_text or _blocking_reasons(missing):
                result.update({"case_status": "blocked", "missing_information": missing, "evidence": evidence, "verification": [{"check": "source-preserving SVG edit", "result": "fail", "detail": missing}]})
                apply_contract(result, contract, {"case_id": case_id, "artifacts": {}, "evidence": evidence, "verification": result["verification"], "change_log": changes, "missing_information": missing, "uncertainty": result["uncertainty"], "case_status": "blocked"})
                synchronize_status(result, contract, "blocked")
                write_json(out / "result.json", result)
                return result
            write_text(out / "figure.svg", svg_text)
            source_svg = Path(spec["edit"]["source_svg"])
            if not source_svg.is_absolute():
                source_svg = Path(case_path).resolve().parent / source_svg
            shutil.copyfile(str(source_svg), str(out / "source_original.svg"))
            write_json(out / "data_map.json", data_map)
            write_json(out / "source_edit.json", edit_reports["edit_record"])
            render_audit = edit_reports["render_audit"]
            annotation_report = edit_reports["annotation"]
            write_json(out / "render_audit.json", render_audit)
            write_json(out / "annotation_check.json", annotation_report)
            export_report = export_figure(out / "figure.svg", out, dpi=export_dpi)
            write_json(out / "export_report.json", export_report)
            verification = verification_records(font_report, annotation_report, render_audit, export_report)
            write_json(out / "verification.json", verification)
            for field, report in (("render_audit", render_audit), ("annotation_check", annotation_report), ("export", export_report)):
                if (report.get("all_pass") is False) or (field != "annotation_check" and report.get("status") != "pass"):
                    missing.append({"field": field, "reason": "post-edit validation did not pass", "blocking": False})
            artifacts = {"editable_source": "figure.svg", "preview": "figure.png" if (out / "figure.png").is_file() else None, "pdf": "figure.pdf" if (out / "figure.pdf").is_file() else None, "exports": [name for name in ("figure.pdf", "figure.png") if (out / name).is_file()], "source_original": "source_original.svg"}
            if not artifacts["preview"] or not artifacts["pdf"]:
                missing.append({"field": "exports", "reason": "edited SVG lacks a valid PDF/PNG export", "blocking": False})
            failed_verifications = [record for record in verification if record.get("result") == "fail"]
            if failed_verifications:
                missing.append({"field": "verification", "reason": "one or more required post-edit verification records failed", "blocking": False})
            case_status = "complete" if not missing and not failed_verifications and annotation_report.get("all_pass") and render_audit.get("status") == "pass" and export_report.get("status") == "pass" else "incomplete"
            write_text(out / "reproduce.sh", _reproduce_command(case_path, out))
            write_json(out / "run_metadata.json", {"entrypoint": "run.py", "mode": "source_preserving_svg_edit", "python": probe["python"], "case_sha256": sha256_file(case_path), "figure_svg_sha256": sha256_file(out / "figure.svg"), "data_map_sha256": sha256_file(out / "data_map.json"), "export": export_report, "network_used": False})
            context = {"case_id": case_id, "artifacts": artifacts, "evidence": evidence, "verification": verification, "change_log": changes, "missing_information": missing, "uncertainty": result["uncertainty"], "case_status": case_status}
            result.update({"case_status": case_status, "artifact": artifacts, "evidence": evidence, "verification": verification, "change_log": changes, "missing_information": missing})
            apply_contract(result, contract, context)
            missing.extend(contract_type_errors(result, contract))
            synchronize_status(result, contract, "blocked" if _blocking_reasons(missing) else ("incomplete" if missing else case_status))
            result["artifact"].update({"data_map": "data_map.json", "annotation_check": "annotation_check.json", "source_original": "source_original.svg", "source_edit": "source_edit.json", "reproduce": "reproduce.sh"})
            write_json(out / "result.json", result)
            return result

        font_report = select_font(_labels(spec), spec.get("style"))
        write_json(out / "font_report.json", font_report)
        if font_report.get("substitution"):
            result["uncertainty"].append("Font substitution: %s -> %s" % (font_report["requested"], font_report["selected"]))
        if font_report.get("status") == "fail":
            missing.append({"field": "font", "reason": "Required glyphs are not covered by an installed font; no figure was emitted to avoid tofu boxes", "blocking": True, "detail": font_report.get("glyph_coverage")})
            result.update({"case_status": "blocked", "missing_information": missing, "verification": [{"check": "font glyph coverage", "result": "fail", "detail": font_report}]})
            apply_contract(result, contract, {"case_id": case_id, "artifacts": {}, "evidence": evidence, "verification": result["verification"], "change_log": [], "missing_information": missing, "uncertainty": result["uncertainty"], "case_status": "blocked"})
            synchronize_status(result, contract, "blocked")
            write_json(out / "result.json", result)
            return result

        data_map, map_issues = build_data_map(spec, manifest)
        write_json(out / "data_map.json", data_map)
        write_json(out / "chart_spec.compiled.json", spec)
        missing.extend(map_issues)
        if _blocking_reasons(map_issues):
            result.update({"case_status": "blocked", "missing_information": missing, "verification": [{"check": "data map validity", "result": "fail", "detail": map_issues}]})
            apply_contract(result, contract, {"case_id": case_id, "artifacts": {}, "evidence": evidence, "verification": result["verification"], "change_log": [], "missing_information": missing, "uncertainty": result["uncertainty"], "case_status": "blocked"})
            synchronize_status(result, contract, "blocked")
            write_json(out / "result.json", result)
            return result
        if not data_map.get("marks") or not data_map.get("panels"):
            missing.append({"field": "source_data", "reason": "no finite, source-mapped chart marks remain after conservative parsing", "blocking": True})
            result.update({"case_status": "blocked", "missing_information": missing})
            apply_contract(result, contract, {"case_id": case_id, "artifacts": {}, "evidence": evidence, "verification": [], "change_log": [], "missing_information": missing, "uncertainty": result["uncertainty"], "case_status": "blocked"})
            synchronize_status(result, contract, "blocked")
            write_json(out / "result.json", result)
            return result

        svg_text, render_audit = render_figure(spec, data_map, spec["style"], font_report)
        write_text(out / "figure.svg", svg_text)
        render_audit = independent_svg_audit(out / "figure.svg", data_map, render_audit)
        write_json(out / "render_audit.json", render_audit)
        export_report = export_figure(out / "figure.svg", out, dpi=export_dpi)
        write_json(out / "export_report.json", export_report)
        annotation_report = annotation_checks(spec, data_map, Path(out / "figure.svg").read_text(encoding="utf-8"))
        write_json(out / "annotation_check.json", annotation_report)
        verification = verification_records(font_report, annotation_report, render_audit, export_report)
        write_json(out / "verification.json", verification)

        if spec.get("review_status") == "inferred_requires_confirmation":
            verification.append({"check": "scientific interpretation reviewed", "result": "fail", "detail": "Draft inference requires Agent inspection and rerun with --spec"})
        for report_name, report in (("render validation", render_audit), ("annotation validation", annotation_report), ("export validation", export_report)):
            if report.get("status") != "pass" and report_name != "annotation validation":
                missing.append({"field": report_name, "reason": "reported status is not pass; see associated JSON", "blocking": False})
        if not annotation_report.get("all_pass"):
            missing.append({"field": "annotation_check", "reason": "one or more of the six required checks failed", "blocking": False})
        if result["parse"]["status"] != "ok":
            missing.append({"field": "parse", "reason": "one or more supplied inputs could not be parsed fully", "blocking": False})
        if export_report.get("pdf", {}).get("fonts_embedded") == "fail":
            missing.append({"field": "pdf_fonts", "reason": "one or more PDF fonts are reported as not embedded", "blocking": False})
        elif export_report.get("pdf", {}).get("fonts_embedded") == "not_verified":
            result["uncertainty"].append("PDF font embedding could not be independently verified in this runtime")
        if any(item.get("verification") == "quote_only" for item in evidence):
            result["uncertainty"].append("Some values have quote-level evidence because no structured table could verify their cells independently")

        artifacts = {"editable_source": "figure.svg", "preview": "figure.png" if (out / "figure.png").is_file() else None, "pdf": "figure.pdf" if (out / "figure.pdf").is_file() else None, "exports": []}
        for filename in ("figure.pdf", "figure.png"):
            if (out / filename).is_file():
                artifacts["exports"].append(filename)
        changes = [{"file": "figure.svg", "change": "generated from chart_spec.json and data_map.json", "reason": "source-bound chart generation", "source": "source_manifest.json"}]
        for panel in spec.get("panels", []):
            if panel.get("aggregation_applied"):
                changes.append({"file": "data_map.json", "change": "explicit aggregation compiled", "reason": panel["aggregation_applied"], "panel": panel.get("panel_id")})
        if font_report.get("substitution_record"):
            changes.append({"file": "figure.svg", "change": "font substituted", "reason": font_report["substitution_record"]})
        artifact_missing = []
        for key in ("editable_source", "preview", "pdf"):
            if not artifacts.get(key):
                artifact_missing.append({"field": key, "reason": "required real artifact was not successfully generated", "blocking": False})
        missing.extend(artifact_missing)
        failed_verifications = [record for record in verification if record.get("result") == "fail"]
        case_status = "complete" if not missing and not failed_verifications and not _blocking_reasons(missing) else "incomplete"
        if spec.get("review_status") == "inferred_requires_confirmation":
            case_status = "incomplete"
        write_text(out / "reproduce.sh", _reproduce_command(case_path, out))
        metadata = {"entrypoint": "run.py", "python": probe["python"], "case_sha256": sha256_file(case_path), "figure_svg_sha256": sha256_file(out / "figure.svg"), "data_map_sha256": sha256_file(out / "data_map.json"), "export": export_report, "network_used": False}
        write_json(out / "run_metadata.json", metadata)
        context = {"case_id": case_id, "artifacts": artifacts, "evidence": evidence, "verification": verification, "change_log": changes, "missing_information": missing, "uncertainty": result["uncertainty"], "case_status": case_status}
        result.update({"case_status": case_status, "artifact": artifacts, "verification": verification, "change_log": changes, "missing_information": missing})
        apply_contract(result, contract, context)
        missing.extend(contract_type_errors(result, contract))
        for missing_key in contract_missing_fields(result, contract):
            missing.append({"field": missing_key, "reason": "required output_contract root key is absent", "blocking": True})
        result["missing_information"] = missing
        write_json(out / "verification.json", verification)
        synchronize_status(result, contract, "blocked" if _blocking_reasons(missing) else case_status)
        result["artifact"] = {"editable_source": artifacts.get("editable_source"), "exports": artifacts["exports"], "preview": artifacts.get("preview"), "data_map": "data_map.json", "annotation_check": "annotation_check.json", "source_manifest": "source_manifest.json", "chart_spec": "chart_spec.json", "chart_spec_compiled": "chart_spec.compiled.json", "reproduce": "reproduce.sh"}
        write_json(out / "result.json", result)
        return result
    except Exception as exc:
        note = {"field": "runtime", "reason": "%s: %s" % (type(exc).__name__, exc), "blocking": True}
        existing_missing = result.get("missing_information", [])
        existing_missing.append(note)
        result.update({"case_id": case_id, "case_status": "failed", "missing_information": existing_missing})
        result.setdefault("parse", {"status": "failed", "notes": []})
        if result["parse"].get("status") == "ok":
            result["parse"]["status"] = "partial"
        result["parse"].setdefault("notes", []).append("Execution stopped safely; no success inferred from partial artifacts")
        try:
            apply_contract(result, contract, {"case_id": case_id, "artifacts": result.get("artifact", {}), "evidence": result.get("evidence", []), "verification": result.get("verification", []), "change_log": result.get("change_log", []), "missing_information": existing_missing, "uncertainty": result.get("uncertainty", []), "case_status": "failed"})
        except Exception:
            pass
        synchronize_status(result, contract, "failed")
        write_json(out / "result.json", result)
        return result


def main():
    parser = argparse.ArgumentParser(description="Generate editable source-bound scientific charts")
    parser.add_argument("--case", required=True, help="Input case.json")
    parser.add_argument("--out", required=True, help="Output directory")
    parser.add_argument("--spec", help="Reviewed chart_spec.json; confirms scientific interpretation")
    arguments = parser.parse_args()
    result = run(arguments.case, arguments.out, arguments.spec)
    print(json.dumps({"case_id": result.get("case_id"), "case_status": result.get("case_status"), "parse_status": result.get("parse", {}).get("status"), "missing_information": len(result.get("missing_information", []))}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
