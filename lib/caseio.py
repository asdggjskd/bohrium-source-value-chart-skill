import csv
import importlib.util
import io
import json
import platform
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .util import quote_cell, read_json, sha256_file, unique_columns

TABLE_SUFFIXES = {".csv", ".tsv", ".json", ".xlsx", ".xlsm", ".txt", ".md"}
SOURCE_SUFFIXES = TABLE_SUFFIXES | {".svg", ".pdf"}


def case_identifier(case):
    for key in ("case_id", "id"):
        value = case.get(key)
        if value not in (None, ""):
            return str(value)
    return "missing_information"


def find_contract(case):
    candidates = [case.get("output_contract"), case.get("contract"), case.get("contracts")]
    spec = case.get("spec")
    if isinstance(spec, dict):
        candidates.append(spec.get("output_contract"))
    for contract in candidates:
        if contract not in (None, "", {}, []):
            return contract
    return None


def contract_keys(contract):
    if isinstance(contract, list):
        keys = []
        for item in contract:
            if isinstance(item, str):
                keys.append(item)
            elif isinstance(item, dict) and item.get("name"):
                keys.append(str(item["name"]))
        return list(dict.fromkeys(keys + ["case_id"]))
    if not isinstance(contract, dict):
        return ["case_id"]
    if isinstance(contract.get("properties"), dict):
        keys = list(contract["properties"])
    elif isinstance(contract.get("fields"), dict):
        keys = list(contract["fields"])
    elif isinstance(contract.get("fields"), list):
        return contract_keys(contract["fields"])
    else:
        keys = [key for key in contract if not str(key).startswith("$")]
    if "case_id" not in keys:
        keys.insert(0, "case_id")
    return keys


def contract_description(contract, key):
    if isinstance(contract, list):
        for item in contract:
            if (isinstance(item, str) and item == key) or (isinstance(item, dict) and item.get("name") == key):
                return item
    if isinstance(contract, dict):
        if isinstance(contract.get("properties"), dict) and key in contract["properties"]:
            return contract["properties"][key]
        if isinstance(contract.get("fields"), dict) and key in contract["fields"]:
            return contract["fields"][key]
        if isinstance(contract.get("fields"), list):
            for item in contract["fields"]:
                if (isinstance(item, str) and item == key) or (isinstance(item, dict) and item.get("name") == key):
                    return item
        return contract.get(key)
    return None


def load_case(case_path):
    path = Path(case_path).resolve()
    case = read_json(path)
    if not isinstance(case, dict):
        raise ValueError("case.json must contain a JSON object")
    task_candidates = [path.parent / "task.md", Path("/input/task.md")]
    task_path = next((item for item in task_candidates if item.is_file()), None)
    task_text = task_path.read_text(encoding="utf-8-sig", errors="replace") if task_path else ""
    return case, task_text, task_path


def _add_manifest_entry(entries, path, base):
    try:
        resolved = Path(path).resolve()
        if not resolved.is_file() or resolved.suffix.lower() not in SOURCE_SUFFIXES:
            return
        if any(item["path"] == str(resolved) for item in entries):
            return
        try:
            name = str(resolved.relative_to(base))
        except ValueError:
            name = resolved.name
        entries.append({
            "name": name.replace("\\", "/"), "path": str(resolved),
            "suffix": resolved.suffix.lower(), "bytes": resolved.stat().st_size,
            "sha256": sha256_file(resolved), "read_status": "available"
        })
    except (OSError, ValueError) as exc:
        entries.append({"name": str(path), "path": str(path), "read_status": "unreadable", "error": str(exc)})


def source_manifest(case_path, case, excluded_paths=None):
    path = Path(case_path).resolve()
    base = path.parent
    excluded = [Path(item).resolve() for item in (excluded_paths or [])]
    entries = []
    _add_manifest_entry(entries, path, base)

    def visit(value):
        if isinstance(value, dict):
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
        elif isinstance(value, str) and len(value) < 4096:
            candidate = Path(value)
            if candidate.suffix.lower() in SOURCE_SUFFIXES:
                resolved = candidate if candidate.is_absolute() else base / candidate
                _add_manifest_entry(entries, resolved, base)

    for key in ("attachments", "materials", "resources", "files", "datasets", "sources", "inputs"):
        visit(case.get(key))
    if base.is_dir():
        for candidate in sorted(base.rglob("*"), key=lambda item: str(item).lower()):
            if candidate.is_file() and candidate.suffix.lower() in SOURCE_SUFFIXES:
                if any(part.lower() in {".git", "node_modules", "__pycache__", ".venv", "venv"} for part in candidate.parts):
                    continue
                try:
                    if any(candidate.resolve().is_relative_to(root) for root in excluded):
                        continue
                except (OSError, ValueError):
                    continue
                _add_manifest_entry(entries, candidate, base)
    return entries


def _rows_from_matrix(matrix, columns, table_name, source_file, row_numbers=None, quotes=None, formulas=None):
    names = unique_columns(columns)
    rows = []
    formulas = formulas or {}
    for offset, values in enumerate(matrix):
        padded = list(values) + [None] * max(0, len(names) - len(values))
        row_number = int(row_numbers[offset]) if row_numbers and offset < len(row_numbers) else offset + 2
        raw = {name: padded[index] if index < len(padded) else None for index, name in enumerate(names)}
        rows.append({
            "row": row_number,
            "values": raw,
            "quote": quotes[offset] if quotes and offset < len(quotes) else json.dumps(raw, ensure_ascii=False),
            "formulas": formulas.get(row_number, {})
        })
    return {"name": table_name, "file": source_file, "columns": names, "rows": rows}


def _decode_text(path):
    data = Path(path).read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), "utf-8-replace"


def read_delimited(path, entry):
    text, encoding = _decode_text(path)
    suffix = Path(path).suffix.lower()
    delimiter = "\t" if suffix == ".tsv" else ","
    if suffix not in {".csv", ".tsv"}:
        stripped = [line for line in text.splitlines() if line.strip()]
        if len(stripped) >= 2 and "\t" in stripped[0]:
            delimiter = "\t"
        else:
            return [], {"encoding": encoding, "note": "not a tabular text file"}
    if suffix == ".csv":
        try:
            delimiter = csv.Sniffer().sniff(text[:8192], delimiters=",;\t").delimiter
        except csv.Error:
            pass
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        headers = next(reader)
    except StopIteration:
        return [], {"encoding": encoding, "note": "empty table"}
    matrix, row_numbers, quotes = [], [], []
    for values in reader:
        if not any(str(cell).strip() for cell in values):
            continue
        matrix.append(values)
        row_numbers.append(reader.line_num)
        quotes.append(",".join(values))
    table = _rows_from_matrix(matrix, headers, entry["name"], entry["name"], row_numbers, quotes)
    table["delimiter"] = delimiter
    table["encoding"] = encoding
    return [table], {"encoding": encoding, "rows": len(matrix)}


def _xml_tag(element):
    return element.tag.rsplit("}", 1)[-1]


def _column_index(reference):
    letters = re.match(r"([A-Z]+)", reference or "")
    if not letters:
        return None
    value = 0
    for char in letters.group(1):
        value = value * 26 + ord(char) - 64
    return value - 1


def _xlsx_stdlib(path, entry):
    tables = []
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            for item in root:
                shared.append("".join(node.text or "" for node in item.iter() if _xml_tag(node) == "t"))
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        relationships = {rel.attrib.get("Id"): rel.attrib.get("Target") for rel in rels}
        for sheet in (node for node in workbook.iter() if _xml_tag(node) == "sheet"):
            rid = next((value for key, value in sheet.attrib.items() if key.endswith("}id") or key == "r:id"), None)
            target = relationships.get(rid, "")
            target = target.lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            if target not in names:
                continue
            root = ET.fromstring(archive.read(target))
            sparse_rows, row_numbers = [], []
            formulas = {}
            for row in (node for node in root.iter() if _xml_tag(node) == "row"):
                cells = {}
                row_number = int(row.attrib.get("r", len(row_numbers) + 1))
                for cell in (node for node in row if _xml_tag(node) == "c"):
                    index = _column_index(cell.attrib.get("r"))
                    if index is None:
                        continue
                    cell_type = cell.attrib.get("t", "n")
                    value_node = next((node for node in cell if _xml_tag(node) == "v"), None)
                    formula_node = next((node for node in cell if _xml_tag(node) == "f"), None)
                    inline_node = next((node for node in cell if _xml_tag(node) == "is"), None)
                    value = value_node.text if value_node is not None else None
                    if cell_type == "s" and value not in (None, ""):
                        value = shared[int(value)]
                    elif cell_type == "inlineStr" and inline_node is not None:
                        value = "".join(node.text or "" for node in inline_node.iter() if _xml_tag(node) == "t")
                    elif cell_type == "b" and value is not None:
                        value = value == "1"
                    if formula_node is not None:
                        formulas.setdefault(row_number, {})[cell.attrib.get("r", str(index + 1))] = {
                            "formula": formula_node.text or "", "cached_value_present": value is not None
                        }
                    cells[index] = value
                if cells:
                    sparse_rows.append(cells)
                    row_numbers.append(row_number)
            if not sparse_rows:
                continue
            width = max(max(row) for row in sparse_rows) + 1
            dense = [[row.get(index) for index in range(width)] for row in sparse_rows]
            headers = dense[0]
            table = _rows_from_matrix(dense[1:], headers, entry["name"] + "#" + sheet.attrib.get("name", "sheet"), entry["name"], row_numbers[1:], formulas=formulas)
            table["sheet"] = sheet.attrib.get("name", "sheet")
            tables.append(table)
    return tables


def read_xlsx(path, entry, notes):
    try:
        if importlib.util.find_spec("openpyxl") is None:
            raise ImportError("openpyxl unavailable")
        import openpyxl
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
        tables = []
        for sheet in workbook.worksheets:
            matrix, row_numbers, formulas = [], [], {}
            for row in sheet.iter_rows():
                values = [cell.value for cell in row]
                if not any(value is not None for value in values):
                    continue
                matrix.append(values)
                row_numbers.append(row[0].row)
            if matrix:
                tables.append(_rows_from_matrix(matrix[1:], matrix[0], entry["name"] + "#" + sheet.title, entry["name"], row_numbers[1:], formulas=formulas))
        workbook.close()
        return tables
    except Exception as exc:
        notes.append("openpyxl path unavailable for %s: %s; using stdlib XLSX reader" % (entry["name"], exc))
        try:
            return _xlsx_stdlib(path, entry)
        except Exception as fallback_exc:
            notes.append("XLSX parsing failed for %s: %s" % (entry["name"], fallback_exc))
            return []


def read_markdown_tables(path, entry):
    text, encoding = _decode_text(path)
    lines = text.splitlines()
    tables = []
    index = 0
    while index + 1 < len(lines):
        header_line, separator = lines[index], lines[index + 1]
        if "|" not in header_line or not re.match(r"^\s*\|?\s*:?-{3,}", separator):
            index += 1
            continue
        split = lambda line: [cell.strip() for cell in line.strip().strip("|").split("|")]
        headers = split(header_line)
        matrix, rows, quotes = [], [], []
        cursor = index + 2
        while cursor < len(lines) and "|" in lines[cursor] and lines[cursor].strip():
            values = split(lines[cursor])
            if len(values) == len(headers):
                matrix.append(values)
                rows.append(cursor + 1)
                quotes.append(lines[cursor])
            cursor += 1
        if matrix:
            tables.append(_rows_from_matrix(matrix, headers, "%s#table_%d" % (entry["name"], len(tables) + 1), entry["name"], rows, quotes))
        index = max(cursor, index + 2)
    return tables


def _record_columns(records):
    """Return stable union columns for an unambiguous array of flat records."""
    if not isinstance(records, list) or not records or any(not isinstance(row, dict) or not row for row in records):
        return None
    if any(("columns" in row or "headers" in row) and ("rows" in row or "data" in row) for row in records):
        return None
    columns = []
    for row in records:
        for key, value in row.items():
            if key in {"_row", "row_number"}:
                continue
            if isinstance(value, (dict, list)):
                return None
            if key not in columns:
                columns.append(key)
    return columns or None


def embedded_tables(case_path, case):
    entry_path = Path(case_path)
    result = []

    def convert(value, name):
        if not isinstance(value, dict):
            return
        columns = value.get("columns") or value.get("headers")
        rows = value.get("rows") or value.get("data")
        if not isinstance(rows, list) or not rows:
            return
        if not isinstance(columns, list) and isinstance(rows[0], dict):
            columns = _record_columns(rows)
        if not isinstance(columns, list) or not columns:
            return
        names = unique_columns(columns)
        converted = []
        for offset, row in enumerate(rows):
            if isinstance(row, dict):
                values = [row.get(column, row.get(str(column))) for column in columns]
                try:
                    row_number = int(row.get("_row", row.get("row_number", offset + 1)))
                except (TypeError, ValueError, OverflowError):
                    return
            elif isinstance(row, list):
                values = row
                row_number = offset + 1
            else:
                continue
            padded = list(values) + [None] * max(0, len(names) - len(values))
            converted.append({"row": row_number, "values": {col: padded[pos] if pos < len(padded) else None for pos, col in enumerate(names)}, "quote": json.dumps(row, ensure_ascii=False), "formulas": {}})
        if converted:
            result.append({"name": str(value.get("name") or value.get("table") or name), "file": entry_path.name, "columns": names, "rows": converted, "embedded": True})

    tables = case.get("tables")
    if isinstance(tables, list):
        for index, value in enumerate(tables, 1):
            convert(value, "table_%d" % index)
    elif isinstance(tables, dict):
        if isinstance(tables.get("rows") or tables.get("data"), list):
            convert(tables, str(tables.get("name") or entry_path.name))
        else:
            for name, value in tables.items():
                convert(value, name)
    for key in ("datasets", "data"):
        value = case.get(key)
        if isinstance(value, list):
            if _record_columns(value):
                convert({"name": key, "data": value}, key)
            else:
                for index, item in enumerate(value, 1):
                    convert(item, "%s_%d" % (key, index))
        elif isinstance(value, dict):
            convert(value, key)
    return result


def _json_tables(path, entry, notes):
    """Read data JSON using table structure before envelope-like key names."""
    value = read_json(path)

    def table_payload(item):
        return isinstance(item, dict) and isinstance(item.get("rows") or item.get("data"), list)

    direct_table = table_payload(value)
    if direct_table:
        table_value = dict(value)
        table_value.setdefault("name", entry["name"])
        return embedded_tables(path, {"tables": [table_value]})
    strong_envelope_keys = {"case_id", "output_contract", "contract", "contracts", "chart_spec", "panels", "edit"}
    if isinstance(value, dict):
        strong_envelope = any(key in value and not table_payload(value[key]) for key in strong_envelope_keys)
        id_envelope = "id" in value and not table_payload(value.get("id"))
        if strong_envelope or id_envelope:
            notes.append("Skipped separate case envelope during table discovery: %s" % entry["name"])
            return []
    if isinstance(value, dict):
        # Names such as "figure" are legitimate table names.  They indicate an
        # envelope only when their value is a non-tabular chart configuration.
        if any(key in value and not table_payload(value[key]) for key in ("chart", "plot", "figure")):
            notes.append("Skipped separate case envelope during table discovery: %s" % entry["name"])
            return []
    if isinstance(value, list):
        if _record_columns(value):
            return embedded_tables(path, {"tables": [{"name": entry["name"], "data": value}]})
        # A JSON array may instead be an array of explicit table objects.
        if all(isinstance(item, dict) for item in value):
            return embedded_tables(path, {"tables": value})
        notes.append("Skipped ambiguous JSON array during table discovery: %s" % entry["name"])
        return []
    if isinstance(value, dict):
        return embedded_tables(path, {"tables": value.get("tables", value)})
    notes.append("Skipped non-tabular JSON value during table discovery: %s" % entry["name"])
    return []


def load_tables(case_path, case, manifest, notes):
    tables = embedded_tables(case_path, case)
    for entry in manifest:
        if entry.get("read_status") != "available":
            continue
        path = Path(entry["path"])
        suffix = path.suffix.lower()
        try:
            if suffix in {".csv", ".tsv"}:
                loaded, metadata = read_delimited(path, entry)
                tables.extend(loaded)
                entry["table_metadata"] = metadata
            elif suffix in {".xlsx", ".xlsm"}:
                tables.extend(read_xlsx(path, entry, notes))
            elif suffix in {".txt", ".md"} and path.name.lower() != "task.md":
                markdown = read_markdown_tables(path, entry)
                if markdown:
                    tables.extend(markdown)
                else:
                    loaded, metadata = read_delimited(path, entry)
                    tables.extend(loaded)
                    entry["table_metadata"] = metadata
            elif suffix == ".json" and path.resolve() != Path(case_path).resolve():
                tables.extend(_json_tables(path, entry, notes))
        except Exception as exc:
            notes.append("Failed to parse %s: %s" % (entry["name"], exc))
    return tables


def probe_environment():
    libraries = {}
    for name in ("openpyxl", "PIL", "fontTools", "cairosvg", "fitz", "pymupdf", "matplotlib", "lxml", "yaml"):
        libraries[name] = importlib.util.find_spec(name) is not None
    commands = {}
    for name in ("libreoffice", "soffice", "pdftoppm", "pdfinfo", "pdftotext", "pdffonts", "rsvg-convert", "fc-list", "fc-match"):
        commands[name] = shutil.which(name)
    font_list = []
    if commands.get("fc-list"):
        try:
            completed = subprocess.run([commands["fc-list"], ":lang=zh", "family", "file"], capture_output=True, text=True, timeout=10)
            font_list = [line for line in completed.stdout.splitlines() if line.strip()][:80]
        except Exception as exc:
            font_list = ["fc-list failed: %s" % exc]
    return {"python": sys.version, "platform": platform.platform(), "libraries": libraries, "commands": commands, "chinese_fonts": font_list, "network_used": False}
