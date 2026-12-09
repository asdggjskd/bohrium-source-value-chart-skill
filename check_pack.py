#!/usr/bin/env python3
import argparse
import json
from pathlib import Path

ALLOWED = {".md", ".json", ".csv", ".txt", ".py", ".sh"}


def check(root):
    root = Path(root).resolve()
    failures = []
    files = sorted((path for path in root.rglob("*") if path.is_file()), key=lambda path: str(path))
    if not (root / "SKILL.md").is_file():
        failures.append("root SKILL.md missing")
    symlinks = [str(path) for path in root.rglob("*") if path.is_symlink()]
    if symlinks:
        failures.append("symlinks present: %s" % symlinks)
    if len(files) > 50:
        failures.append("file count %d exceeds 50" % len(files))
    total = 0
    crlf = 0
    for path in files:
        size = path.stat().st_size
        total += size
        if size > 500 * 1024:
            failures.append("file exceeds 500KB: %s" % path.relative_to(root))
        if path.suffix.lower() not in ALLOWED:
            failures.append("forbidden extension: %s" % path.relative_to(root))
            continue
        data = path.read_bytes()
        if data.startswith(b"\xef\xbb\xbf"):
            failures.append("UTF-8 BOM: %s" % path.relative_to(root))
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            failures.append("non-UTF-8 text: %s" % path.relative_to(root))
            continue
        if path.suffix.lower() in {".py", ".sh", ".md", ".json"}:
            crlf += data.count(b"\r\n")
        if path.name == "SKILL.md":
            if len(text.splitlines()) > 60:
                failures.append("SKILL.md exceeds 60 lines")
            if not text.startswith("---\n") or "\n---\n" not in text[4:]:
                failures.append("SKILL.md frontmatter missing or not LF")
            else:
                frontmatter = text.split("---", 2)[1]
                try:
                    import yaml
                    metadata = yaml.safe_load(frontmatter)
                except Exception as exc:
                    failures.append("frontmatter YAML parse failed: %s" % exc)
                    metadata = None
                if not isinstance(metadata, dict) or not metadata.get("name") or not metadata.get("description"):
                    failures.append("frontmatter requires name and description")
        if path.suffix == ".json":
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                failures.append("invalid JSON %s: %s" % (path.relative_to(root), exc))
    if total > 2 * 1024 * 1024:
        failures.append("total bytes %d exceed 2MB" % total)
    if crlf:
        failures.append("CRLF count %d is nonzero" % crlf)
    github = root / "GITHUB_URL.txt"
    if not github.is_file() or not github.read_text(encoding="utf-8").splitlines()[0].startswith("https://github.com/"):
        failures.append("GITHUB_URL.txt first line is not a GitHub HTTPS URL")
    report = {"root": str(root), "files": len(files), "bytes": total, "crlf": crlf, "symlinks": len(symlinks), "status": "pass" if not failures else "fail", "failures": failures}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return not failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    arguments = parser.parse_args()
    raise SystemExit(0 if check(arguments.root) else 1)
