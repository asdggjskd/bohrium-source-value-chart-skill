import importlib.util
import math
import re
import shutil
import struct
import subprocess
from pathlib import Path

from .util import sha256_file


TEXT_EVIDENCE_CHARACTER_LIMIT = 20000
SPAN_EVIDENCE_LIMIT = 500
SCIENTIFIC_EVIDENCE_NOTE = "Extracted PDF text and page bounds are export-structure evidence only; they do not verify scientific correctness."


def _fitz_available():
    return importlib.util.find_spec("fitz") is not None or importlib.util.find_spec("pymupdf") is not None


def _load_fitz():
    try:
        return importlib.import_module("fitz")
    except ImportError:
        return importlib.import_module("pymupdf")


def _subprocess(command, timeout=90):
    """Keep stdout parseable and stderr separate, including warning-producing runs."""
    try:
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
        return completed.returncode, completed.stdout or "", completed.stderr or ""
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def _command_detail(stdout, stderr):
    detail = (stderr or "").strip() or (stdout or "").strip()
    return detail[-1200:]


def _cairosvg(svg_path, kind, target, dpi):
    if importlib.util.find_spec("cairosvg") is None:
        return False, "cairosvg unavailable"
    try:
        import cairosvg
        if kind == "pdf":
            cairosvg.svg2pdf(url=str(svg_path), write_to=str(target), dpi=dpi)
        else:
            cairosvg.svg2png(url=str(svg_path), write_to=str(target), dpi=dpi)
        return target.is_file() and target.stat().st_size > 100, "cairosvg"
    except Exception as exc:
        return False, "cairosvg failed: %s" % exc


def _fitz_svg(svg_path, kind, target, dpi):
    if not _fitz_available():
        return False, "PyMuPDF unavailable"
    try:
        fitz = _load_fitz()
        document = fitz.open(stream=Path(svg_path).read_bytes(), filetype="svg")
        if kind == "pdf":
            data = document.convert_to_pdf()
            Path(target).write_bytes(data)
        else:
            scale = float(dpi) / 96.0
            pixmap = document[0].get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            pixmap.save(str(target))
        document.close()
        return Path(target).is_file() and Path(target).stat().st_size > 100, "PyMuPDF SVG"
    except Exception as exc:
        return False, "PyMuPDF SVG failed: %s" % exc


def _rsvg(svg_path, kind, target, dpi):
    executable = shutil.which("rsvg-convert")
    if not executable:
        return False, "rsvg-convert unavailable"
    code, stdout, stderr = _subprocess([executable, "--format", kind, "--dpi-x", str(dpi), "--dpi-y", str(dpi), "--output", str(target), str(svg_path)])
    return code == 0 and Path(target).is_file(), "rsvg-convert: " + _command_detail(stdout, stderr)


def _pdf_to_png(pdf_path, target, dpi):
    executable = shutil.which("pdftoppm")
    if executable:
        prefix = str(Path(target).with_suffix(""))
        code, stdout, stderr = _subprocess([executable, "-f", "1", "-singlefile", "-r", str(dpi), "-png", str(pdf_path), prefix])
        if code == 0 and Path(target).is_file():
            return True, "pdftoppm"
        pdftoppm_error = _command_detail(stdout, stderr)
    else:
        pdftoppm_error = "pdftoppm unavailable"
    if _fitz_available() and Path(pdf_path).is_file():
        try:
            fitz = _load_fitz()
            document = fitz.open(str(pdf_path))
            scale = float(dpi) / 72.0
            pixmap = document[0].get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            pixmap.save(str(target))
            document.close()
            return True, "PyMuPDF PDF rasterizer"
        except Exception as exc:
            return False, "%s; PyMuPDF PDF failed: %s" % (pdftoppm_error, exc)
    return False, pdftoppm_error


def _parse_pdffonts(output):
    """Parse Poppler's table from the right, where emb/sub/uni have fixed tokens."""
    parsed = {"inspected": False, "fonts": [], "font_free": None, "fonts_embedded": "not_verified", "parse_errors": []}
    lines = (output or "").splitlines()
    header_index = next((index for index, line in enumerate(lines) if re.search(r"\bname\b.*\btype\b.*\bencoding\b.*\bemb\b.*\bsub\b.*\buni\b.*\bobject\s+ID\b", line, re.IGNORECASE)), None)
    if header_index is None:
        parsed["parse_errors"].append("pdffonts header was not present")
        return parsed
    row_pattern = re.compile(r"^(?P<prefix>.+?)\s+(?P<emb>yes|no)\s+(?P<sub>yes|no)\s+(?P<uni>yes|no)\s+(?P<object>\d+)\s+(?P<generation>\d+)\s*$", re.IGNORECASE)
    for line in lines[header_index + 1:]:
        stripped = line.strip()
        if not stripped or set(stripped) <= {"-", " "}:
            continue
        match = row_pattern.match(line)
        if not match:
            parsed["parse_errors"].append("unparsed pdffonts row: %s" % stripped[:200])
            continue
        prefix = match.group("prefix").split()
        if not prefix:
            parsed["parse_errors"].append("pdffonts row has no font name")
            continue
        font = {
            "basefont": prefix[0],
            "type": " ".join(prefix[1:-1]) if len(prefix) > 2 else (prefix[1] if len(prefix) > 1 else ""),
            "encoding": prefix[-1] if len(prefix) > 2 else None,
            "embedded": match.group("emb").lower() == "yes",
            "subset": match.group("sub").lower() == "yes",
            "unicode": match.group("uni").lower() == "yes",
            "object_id": "%s %s" % (match.group("object"), match.group("generation"))
        }
        parsed["fonts"].append(font)
    if parsed["parse_errors"]:
        return parsed
    parsed["inspected"] = True
    parsed["font_free"] = not parsed["fonts"]
    parsed["fonts_embedded"] = "pass" if parsed["font_free"] or all(font["embedded"] for font in parsed["fonts"]) else "fail"
    return parsed


def _inspect_pdffonts(path):
    executable = shutil.which("pdffonts")
    if not executable:
        return {"inspected": False, "fonts": [], "font_free": None, "fonts_embedded": "not_verified", "detail": "pdffonts unavailable"}
    code, stdout, stderr = _subprocess([executable, str(path)], timeout=30)
    parsed = _parse_pdffonts(stdout)
    parsed["backend"] = "pdffonts"
    if code != 0:
        parsed.update({"inspected": False, "font_free": None, "fonts_embedded": "not_verified"})
    if code != 0 or not parsed["inspected"] or stderr.strip():
        parsed["detail"] = _command_detail(stdout, stderr) or "; ".join(parsed.get("parse_errors", []))
    return parsed


def _fitz_fonts(document):
    result = {"inspected": True, "fonts": [], "font_free": None, "fonts_embedded": "not_verified", "backend": "PyMuPDF", "scope": "all_pages", "errors": []}
    if getattr(document, "needs_pass", 0):
        result["inspected"] = False
        result["errors"].append("PDF requires a password before fonts can be inspected")
        return result
    for page_index in range(len(document)):
        try:
            page_fonts = document[page_index].get_fonts(full=True)
        except Exception as exc:
            result["inspected"] = False
            result["errors"].append("page %d: %s" % (page_index + 1, exc))
            continue
        for font in page_fonts:
            xref, ext, font_type, basefont = font[:4]
            extraction_error = None
            try:
                extracted = document.extract_font(xref)
                has_data = bool(extracted and len(extracted) > 3 and extracted[3])
            except Exception as exc:
                has_data = False
                extraction_error = str(exc)
                result["inspected"] = False
                result["errors"].append("page %d font %s: %s" % (page_index + 1, basefont, exc))
            record = {"basefont": basefont, "type": font_type, "embedded": has_data, "page": page_index + 1, "xref": xref}
            if extraction_error:
                record["inspection_error"] = extraction_error
            result["fonts"].append(record)
    if result["inspected"]:
        result["font_free"] = not result["fonts"]
        result["fonts_embedded"] = "pass" if result["font_free"] or all(font["embedded"] for font in result["fonts"]) else "fail"
    return result


def _fitz_text_and_page_bounds(document):
    evidence = {"status": "pass", "backend": "PyMuPDF", "scope": "all_pages", "pages": [], "scientific_correctness_verified": False, "note": SCIENTIFIC_EVIDENCE_NOTE, "errors": []}
    page_bounds = []
    for page_index in range(len(document)):
        page = document[page_index]
        number = page_index + 1
        bounds_record = {"page": number, "bounds": None, "text_span_count": 0, "text_spans_outside_bounds": None, "span_bounds_status": "not_verified"}
        try:
            rect = page.rect
            bounds = [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)]
            bounds_record["bounds"] = bounds
        except Exception as exc:
            bounds = None
            evidence["errors"].append("page %d bounds: %s" % (number, exc))
        text = ""
        try:
            text = page.get_text("text") or ""
        except Exception as exc:
            evidence["status"] = "not_verified"
            evidence["errors"].append("page %d text: %s" % (number, exc))
        evidence["pages"].append({"page": number, "text": text[:TEXT_EVIDENCE_CHARACTER_LIMIT], "character_count": len(text), "text_truncated": len(text) > TEXT_EVIDENCE_CHARACTER_LIMIT})
        try:
            text_dict = page.get_text("dict")
            spans = [span for block in text_dict.get("blocks", []) for line in block.get("lines", []) for span in line.get("spans", [])]
            outside = []
            recorded_spans = []
            for span in spans:
                bbox = [float(value) for value in span.get("bbox", (0, 0, 0, 0))]
                if len(recorded_spans) < SPAN_EVIDENCE_LIMIT:
                    recorded_spans.append({"text": span.get("text", ""), "bbox": bbox})
                if bounds is not None and len(bbox) == 4:
                    tolerance = 0.5
                    if bbox[0] < bounds[0] - tolerance or bbox[1] < bounds[1] - tolerance or bbox[2] > bounds[2] + tolerance or bbox[3] > bounds[3] + tolerance:
                        outside.append({"text": span.get("text", ""), "bbox": bbox})
            bounds_record.update({
                "text_span_count": len(spans), "text_spans_outside_bounds": len(outside) if bounds is not None else None,
                "span_bounds_status": "pass" if bounds is not None else "not_verified",
                "span_bounds": recorded_spans, "span_bounds_truncated": len(spans) > len(recorded_spans),
                "outside_span_examples": outside[:20]
            })
        except Exception as exc:
            evidence["errors"].append("page %d span bounds: %s" % (number, exc))
        page_bounds.append(bounds_record)
    if evidence["errors"]:
        evidence["detail"] = "; ".join(evidence["errors"])[:2000]
    return evidence, page_bounds


def _pdftotext_evidence(path):
    executable = shutil.which("pdftotext")
    if not executable:
        return {"status": "not_verified", "backend": None, "detail": "pdftotext unavailable", "scientific_correctness_verified": False, "note": SCIENTIFIC_EVIDENCE_NOTE}
    code, stdout, stderr = _subprocess([executable, "-layout", "-enc", "UTF-8", str(path), "-"], timeout=45)
    if code != 0:
        return {"status": "not_verified", "backend": "pdftotext", "detail": _command_detail(stdout, stderr), "scientific_correctness_verified": False, "note": SCIENTIFIC_EVIDENCE_NOTE}
    page_texts = stdout.split("\f")
    if page_texts and not page_texts[-1]:
        page_texts.pop()
    return {
        "status": "pass", "backend": "pdftotext", "scope": "all_pages",
        "pages": [{"page": index, "text": text[:TEXT_EVIDENCE_CHARACTER_LIMIT], "character_count": len(text), "text_truncated": len(text) > TEXT_EVIDENCE_CHARACTER_LIMIT} for index, text in enumerate(page_texts, 1)],
        "scientific_correctness_verified": False, "note": SCIENTIFIC_EVIDENCE_NOTE
    }


def _pdfinfo(path):
    executable = shutil.which("pdfinfo")
    if not executable:
        return {"inspected": False, "detail": "pdfinfo unavailable"}
    code, stdout, stderr = _subprocess([executable, str(path)], timeout=30)
    pages_match = re.search(r"^Pages:\s+(\d+)", stdout, re.MULTILINE)
    pages = int(pages_match.group(1)) if pages_match else 0
    return {"inspected": code == 0 and pages > 0, "pages": pages, "backend": "pdfinfo", "detail": _command_detail(stdout, stderr) if code != 0 or not pages_match else ""}


def _apply_font_result(result, font_result):
    result["fonts"] = font_result.get("fonts", [])
    result["fonts_embedded"] = font_result.get("fonts_embedded", "not_verified")
    result["font_free"] = font_result.get("font_free")
    result["fonts_inspected"] = bool(font_result.get("inspected"))
    if font_result.get("inspected"):
        result["font_backend"] = font_result.get("backend")
        result["font_inspection_scope"] = font_result.get("scope", "all_pages")
    detail = font_result.get("detail") or "; ".join(font_result.get("errors", []))
    if detail:
        result["font_inspection_detail"] = detail


def inspect_pdf(path):
    result = {
        "valid": False, "pages": 0, "fonts": [], "fonts_embedded": "not_verified",
        "font_free": None, "fonts_inspected": False, "font_backend": None,
        "page_bounds": [],
        "text_evidence": {"status": "not_verified", "backend": None, "scientific_correctness_verified": False, "note": SCIENTIFIC_EVIDENCE_NOTE}
    }
    fitz_error = None
    font_result = None
    document = None
    try:
        fitz = _load_fitz()
        document = fitz.open(str(path))
        result["pages"] = len(document)
        result["valid"] = len(document) > 0
        result["parse_backend"] = "PyMuPDF"
        font_result = _fitz_fonts(document)
        _apply_font_result(result, font_result)
        text_evidence, page_bounds = _fitz_text_and_page_bounds(document)
        result["text_evidence"] = text_evidence
        result["page_bounds"] = page_bounds
    except Exception as exc:
        fitz_error = str(exc)
        result["fitz_detail"] = fitz_error
    finally:
        if document is not None:
            try:
                document.close()
            except Exception:
                pass

    if font_result is None or not font_result.get("inspected"):
        fallback_fonts = _inspect_pdffonts(path)
        if fallback_fonts.get("inspected"):
            _apply_font_result(result, fallback_fonts)
        elif font_result is None:
            _apply_font_result(result, fallback_fonts)
        elif fallback_fonts.get("detail"):
            existing = result.get("font_inspection_detail", "")
            result["font_inspection_detail"] = "; ".join(item for item in (existing, fallback_fonts["detail"]) if item)

    if not result["valid"]:
        info = _pdfinfo(path)
        if info.get("inspected"):
            result.update({"valid": True, "pages": info["pages"], "parse_backend": "pdfinfo"})
        elif info.get("detail"):
            result["pdfinfo_detail"] = info["detail"]

    if result["text_evidence"].get("status") != "pass":
        result["text_evidence"] = _pdftotext_evidence(path)

    if not result["valid"]:
        try:
            signature = Path(path).read_bytes()[:5] == b"%PDF-"
            details = [item for item in (fitz_error, result.get("pdfinfo_detail")) if item]
            result.update({"valid": False, "pages": 0, "signature_present": signature, "detail": "PDF could not be parsed; signature alone is not accepted: %s" % ("; ".join(details) or "no PDF parser available")})
        except OSError as read_exc:
            result["detail"] = str(read_exc)
    return result


def _sample_pixmap_colors(pixmap, max_samples=4000):
    """Sample whole pixels, accounting for channels and padded row stride."""
    width, height, channels = int(pixmap.width), int(pixmap.height), int(pixmap.n)
    row_stride = int(getattr(pixmap, "stride", width * channels))
    if width <= 0 or height <= 0 or channels <= 0 or row_stride < width * channels or max_samples <= 0:
        raise ValueError("invalid pixmap dimensions, channels, stride, or sampling budget")
    samples = pixmap.samples
    total_pixels = width * height
    pixel_step = max(1, int(math.ceil(float(total_pixels) / float(max_samples))))
    observed = set()
    sampled_pixels = 0
    for flat_index in range(0, total_pixels, pixel_step):
        row, column = divmod(flat_index, width)
        offset = row * row_stride + column * channels
        pixel = bytes(samples[offset:offset + channels])
        if len(pixel) != channels:
            raise ValueError("decoded pixmap samples are truncated")
        observed.add(pixel)
        sampled_pixels += 1
    return observed, {"sampled_pixels": sampled_pixels, "pixel_sample_step": pixel_step, "row_stride": row_stride, "channels": channels}


def inspect_png(path):
    result = {"valid": False, "non_blank": "not_verified", "width": 0, "height": 0, "bytes": 0}
    try:
        data = Path(path).read_bytes()
        result["bytes"] = len(data)
        if data[:8] != b"\x89PNG\r\n\x1a\n" or len(data) < 24:
            return result
        result["width"], result["height"] = struct.unpack(">II", data[16:24])
        result["valid"] = result["width"] > 0 and result["height"] > 0
        try:
            fitz = _load_fitz()
            pixmap = fitz.Pixmap(str(path))
            observed, sampling = _sample_pixmap_colors(pixmap)
            result["non_blank"] = "pass" if len(observed) > 1 else "fail"
            result["sampled_colors"] = len(observed)
            result.update(sampling)
        except Exception as exc:
            result["detail"] = "decoded pixel check unavailable: %s" % exc
    except (OSError, struct.error) as exc:
        result["detail"] = str(exc)
    return result


def export_figure(svg_path, out_dir, dpi=200):
    out = Path(out_dir)
    pdf_path, png_path = out / "figure.pdf", out / "figure.png"
    for target in (pdf_path, png_path):
        if target.is_file():
            target.unlink()
    source_svg_sha256 = sha256_file(svg_path)
    attempts = []
    pdf_ok = False
    for backend in ("cairosvg", "rsvg-convert", "PyMuPDF"):
        if backend == "cairosvg":
            ok, detail = _cairosvg(svg_path, "pdf", pdf_path, dpi)
        elif backend == "rsvg-convert":
            ok, detail = _rsvg(svg_path, "pdf", pdf_path, dpi)
        else:
            ok, detail = _fitz_svg(svg_path, "pdf", pdf_path, dpi)
        attempts.append({"target": "pdf", "backend": backend, "status": "pass" if ok else "unavailable_or_failed", "detail": detail})
        if ok:
            pdf_ok = True
            break
    png_ok = False
    for backend in ("cairosvg", "rsvg-convert", "pdftoppm-or-PyMuPDF"):
        if backend == "cairosvg":
            ok, detail = _cairosvg(svg_path, "png", png_path, dpi)
        elif backend == "rsvg-convert":
            ok, detail = _rsvg(svg_path, "png", png_path, dpi)
        elif pdf_ok:
            ok, detail = _pdf_to_png(pdf_path, png_path, dpi)
        else:
            ok, detail = _fitz_svg(svg_path, "png", png_path, dpi)
        attempts.append({"target": "png", "backend": backend, "status": "pass" if ok else "unavailable_or_failed", "detail": detail})
        if ok:
            png_ok = True
            break
    pdf_info = inspect_pdf(pdf_path) if pdf_path.is_file() else {"valid": False, "detail": "PDF missing"}
    png_info = inspect_png(png_path) if png_path.is_file() else {"valid": False, "non_blank": "fail", "detail": "PNG missing"}
    return {
        "pdf": pdf_info, "png": png_info, "attempts": attempts,
        "pdf_backend": next((item["detail"] for item in attempts if item["target"] == "pdf" and item["status"] == "pass"), None),
        "png_backend": next((item["detail"] for item in attempts if item["target"] == "png" and item["status"] == "pass"), None),
        "png_dpi": dpi,
        "source_svg_sha256": source_svg_sha256,
        "figure_pdf_sha256": sha256_file(pdf_path) if pdf_path.is_file() else None,
        "figure_png_sha256": sha256_file(png_path) if png_path.is_file() else None,
        "status": "pass" if pdf_info.get("valid") and png_info.get("valid") and png_info.get("non_blank") == "pass" else "fail"
    }
