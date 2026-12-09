import os
import re
import shutil
import subprocess
from pathlib import Path

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _run(command, timeout=10):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _known_windows_fonts():
    if os.name != "nt":
        return []
    root = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    candidates = []
    for filename, family in (("msyh.ttc", "Microsoft YaHei"), ("simhei.ttf", "SimHei"), ("simsun.ttc", "SimSun"), ("arial.ttf", "Arial")):
        path = root / filename
        if path.is_file():
            candidates.append({"family": family, "file": str(path), "cjk": family != "Arial"})
    return candidates


def _fontconfig_candidates():
    executable = shutil.which("fc-list")
    if not executable:
        return []
    candidates = []
    for lang, cjk in ((":lang=zh", True), ("", False)):
        command = [executable] + ([lang] if lang else []) + ["family", "file"]
        completed = _run(command)
        if not completed or completed.returncode != 0:
            continue
        for line in completed.stdout.splitlines():
            if not line.strip():
                continue
            file_part = line.split(":", 1)[0]
            family_part = line.split(":", 1)[1] if ":" in line else line
            family = family_part.split(":style", 1)[0].strip().split(",")[0]
            if family:
                candidates.append({"family": family, "file": file_part, "cjk": cjk})
        if candidates and cjk:
            break
    return candidates


def _match_generic():
    executable = shutil.which("fc-match")
    if executable:
        completed = _run([executable, "-f", "%{file}\n%{family}\n", "sans-serif"])
        if completed and completed.returncode == 0:
            lines = completed.stdout.splitlines()
            if lines:
                return {"family": lines[1].strip().split(",")[0] if len(lines) > 1 else "sans-serif", "file": lines[0].strip(), "cjk": False}
    return {"family": "DejaVu Sans", "file": None, "cjk": False}


def _glyph_coverage(font_file, characters):
    if not characters:
        return {"status": "pass", "missing": [], "method": "no_non_ascii_glyphs"}
    if not CJK_RE.search("".join(characters)):
        return {"status": "not_verified", "missing": [], "method": "non_CJK_symbols_require_renderer_check"}
    if not font_file:
        return {"status": "fail", "missing": sorted(characters), "method": "no_font_file"}
    try:
        from fontTools.ttLib import TTFont
        try:
            font = TTFont(font_file, fontNumber=0, lazy=True)
        except TypeError:
            font = TTFont(font_file, lazy=True)
        cmap = {}
        for table in font["cmap"].tables:
            cmap.update(table.cmap)
        missing = sorted(char for char in characters if ord(char) not in cmap)
        font.close()
        return {"status": "pass" if not missing else "fail", "missing": missing, "method": "fontTools cmap"}
    except Exception as exc:
        return {"status": "not_verified", "missing": [], "method": "font file discovered; cmap unavailable: %s" % exc}


def select_font(texts, style=None):
    style = style or {}
    font_style = style.get("fonts", {}) if isinstance(style.get("fonts", {}), dict) else {}
    requested = font_style.get("family") or "Noto Sans CJK SC"
    labels = [str(text) for text in texts if text not in (None, "")]
    needs_cjk = any(CJK_RE.search(text) for text in labels)
    characters = sorted(set(char for text in labels for char in CJK_RE.findall(text)))
    candidates = _known_windows_fonts() + _fontconfig_candidates()
    unique = []
    seen = set()
    for candidate in candidates:
        key = (candidate.get("family"), candidate.get("file"))
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    requested_match = next((item for item in unique if item["family"].lower() == requested.lower()), None)
    cjk_match = next((item for item in unique if item.get("cjk")), None)
    generic_match = next((item for item in unique if not item.get("cjk") and "dejavu" in item["family"].lower()), None)
    if needs_cjk:
        selected = requested_match if requested_match and requested_match.get("cjk") else cjk_match
    else:
        selected = requested_match or generic_match
    selected = selected or cjk_match or generic_match or _match_generic()
    substitution = selected["family"].lower() != requested.lower()
    coverage = _glyph_coverage(selected.get("file"), characters)
    fallbacks = font_style.get("fallbacks") or ["Arial", "DejaVu Sans"]
    stack = ", ".join("'%s'" % name.replace("'", "") for name in [selected["family"]] + list(fallbacks))
    return {
        "requested": requested, "selected": selected["family"], "file": selected.get("file"),
        "font_family_svg": stack, "needs_cjk": needs_cjk, "substitution": substitution,
        "substitution_record": {"from": requested, "to": selected["family"]} if substitution else None,
        "glyph_coverage": coverage,
        "status": "pass" if coverage["status"] != "fail" else "fail",
        "candidates_checked": [item["family"] for item in unique[:20]]
    }
