import importlib.util
import shutil
import struct
import subprocess
from pathlib import Path

from .util import sha256_file


def _fitz_available():
    return importlib.util.find_spec("fitz") is not None or importlib.util.find_spec("pymupdf") is not None


def _load_fitz():
    try:
        return importlib.import_module("fitz")
    except ImportError:
        return importlib.import_module("pymupdf")


def _subprocess(command, timeout=90):
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        return completed.returncode, (completed.stderr or completed.stdout)[-1200:]
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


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
    code, detail = _subprocess([executable, "--format", kind, "--dpi-x", str(dpi), "--dpi-y", str(dpi), "--output", str(target), str(svg_path)])
    return code == 0 and Path(target).is_file(), "rsvg-convert: " + detail


def _pdf_to_png(pdf_path, target, dpi):
    executable = shutil.which("pdftoppm")
    if executable:
        prefix = str(Path(target).with_suffix(""))
        code, detail = _subprocess([executable, "-f", "1", "-singlefile", "-r", str(dpi), "-png", str(pdf_path), prefix])
        if code == 0 and Path(target).is_file():
            return True, "pdftoppm"
        pdftoppm_error = detail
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


def inspect_pdf(path):
    result = {"valid": False, "pages": 0, "fonts": [], "fonts_embedded": "not_verified"}
    try:
        fitz = _load_fitz()
        document = fitz.open(str(path))
        result["pages"] = len(document)
        result["valid"] = len(document) > 0
        embedded = []
        if len(document):
            for font in document[0].get_fonts(full=True):
                xref, ext, font_type, basefont = font[:4]
                try:
                    extracted = document.extract_font(xref)
                    has_data = bool(extracted and len(extracted) > 3 and extracted[3])
                except Exception:
                    has_data = False
                embedded.append(has_data)
                result["fonts"].append({"basefont": basefont, "type": font_type, "embedded": has_data})
        if embedded:
            result["fonts_embedded"] = "pass" if all(embedded) else "fail"
        document.close()
    except Exception as exc:
        executable = shutil.which("pdfinfo")
        if executable and Path(path).is_file():
            code, detail = _subprocess([executable, str(path)], timeout=30)
            if code == 0:
                    pages_match = __import__("re").search(r"^Pages:\s+(\d+)", detail, __import__("re").MULTILINE)
                    result.update({"valid": True, "pages": int(pages_match.group(1)) if pages_match else 1, "parse_backend": "pdfinfo"})
                    return result
        try:
            signature = Path(path).read_bytes()[:5] == b"%PDF-"
            result.update({"valid": False, "pages": 0, "signature_present": signature, "detail": "PDF could not be parsed; signature alone is not accepted: %s" % exc})
        except OSError as read_exc:
            result["detail"] = str(read_exc)
    return result


def inspect_png(path):
    result = {"valid": False, "non_blank": "not_verified", "width": 0, "height": 0, "bytes": 0}
    try:
        data = Path(path).read_bytes()
        result["bytes"] = len(data)
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            return result
        result["width"], result["height"] = struct.unpack(">II", data[16:24])
        result["valid"] = result["width"] > 0 and result["height"] > 0 and len(data) > 100
        try:
            fitz = _load_fitz()
            pixmap = fitz.Pixmap(str(path))
            samples = pixmap.samples
            stride = max(1, len(samples) // 4000)
            observed = {samples[index:index + min(3, pixmap.n)] for index in range(0, len(samples), stride)}
            result["non_blank"] = "pass" if len(observed) > 2 else "fail"
            result["sampled_colors"] = len(observed)
        except Exception as exc:
            result["detail"] = "decoded pixel check unavailable: %s" % exc
    except OSError as exc:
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
