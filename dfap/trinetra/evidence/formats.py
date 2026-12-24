"""Bounded, content-verified readers for CSV/TSV, JSON/JSONL, XLSX and logs.

Readers never execute content, never resolve paths and never follow external
references. They yield ``RawRecord`` objects holding the original field
strings and a pointer (row, line, sheet) back into the immutable source.
Format is decided from the file extension *and* verified against the bytes;
a mismatch (for example a ZIP container named ``.csv``) is refused.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, time

from dfap.trinetra.errors import InvalidSource

PARSER_VERSION = "trinetra.formats.v1"
EXTENSIONS = {"csv": "CSV", "tsv": "TSV", "json": "JSON", "jsonl": "JSONL", "ndjson": "JSONL",
              "xlsx": "XLSX", "log": "LOG", "txt": "LOG"}
SOURCE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.()-]{0,159}\.([A-Za-z0-9]{2,6})\Z")


@dataclass
class RawRecord:
    index: int
    pointer: dict
    fields: dict | None
    error: str | None = None
    log_format: str | None = None


@dataclass
class ParsedSource:
    detected_format: str
    headers: list[str]
    records: list[RawRecord]
    notes: list[str] = field(default_factory=list)


def detect_format(source_name: str, raw: bytes) -> str:
    if not isinstance(source_name, str) or not SOURCE_NAME.fullmatch(source_name) or ".." in source_name:
        raise InvalidSource("A plain filename with a supported extension is required")
    ext = source_name.rsplit(".", 1)[1].lower()
    fmt = EXTENSIONS.get(ext)
    if fmt is None:
        raise InvalidSource(f"Unsupported evidence format '.{ext}'")
    if _dangerous(raw):   # M15.08: executables, scripts and other archives are never evidence sources here
        raise InvalidSource("Executable, script or archive content is not accepted as an evidence source")
    is_zip = raw[:4] == b"PK\x03\x04"
    if fmt == "XLSX" and not is_zip:
        raise InvalidSource("File named .xlsx is not an Office Open XML workbook")
    if fmt != "XLSX" and (is_zip or raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" or raw[:5] == b"%PDF-"):
        raise InvalidSource("Binary container content does not match the declared text format")
    return fmt


_SIGNATURES = (b"\x7fELF", b"\x1f\x8b", b"7z\xbc\xaf\x27\x1c", b"Rar!\x1a\x07", b"\xca\xfe\xba\xbe",
               b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe", b"BZh", b"\xfd7zXZ\x00",
               b"\x28\xb5\x2f\xfd", b"\x00asm")


def _dangerous(raw: bytes) -> bool:
    head = bytes(raw[:1024])
    if head.startswith(_SIGNATURES) or head.startswith(b"#!"):
        return True
    if head.startswith(b"MZ") and b"PE\x00\x00" in head:   # Windows PE executable
        return True
    return len(raw) > 262 and bytes(raw[257:262]) == b"ustar"   # tar archive


def _text(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InvalidSource("Text evidence must be UTF-8 encoded") from None
    if "\x00" in text:
        raise InvalidSource("NUL bytes are not permitted in text evidence")
    return text


def _scalar(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite number")
        return repr(value) if value != int(value) or abs(value) >= 1e15 else str(int(value))
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    return str(value)


def _flatten(obj: dict, prefix="", depth=0) -> dict:
    if depth > 3:
        raise ValueError("nesting deeper than 3 levels")
    out = {}
    for key, value in obj.items():
        name = f"{prefix}{key}"
        if not str(key).strip():
            raise ValueError("empty field name")
        if isinstance(value, dict):
            out.update(_flatten(value, f"{name}.", depth + 1))
        elif isinstance(value, list):
            if any(isinstance(v, (dict, list)) for v in value):
                raise ValueError("lists of objects are not supported")
            out[name] = ";".join(_scalar(v) or "" for v in value)
        else:
            out[name] = _scalar(value)
    return out


class _Limits:
    def __init__(self, max_records, max_columns):
        self.max_records, self.max_columns = max_records, max_columns

    def check(self, count, headers):
        if count > self.max_records:
            raise InvalidSource(f"Source exceeds the {self.max_records} record limit")
        if len(headers) > self.max_columns:
            raise InvalidSource(f"Source exceeds the {self.max_columns} column limit")


def _delimited(text, delimiter, limits) -> ParsedSource:
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    try:
        headers = next(reader)
    except StopIteration:
        raise InvalidSource("Source has no header row") from None
    except csv.Error:
        raise InvalidSource("Malformed header row") from None
    headers = [h.strip() for h in headers]
    if not headers or any(not h for h in headers) or len(set(headers)) != len(headers):
        raise InvalidSource("Header row must have unique, non-empty column names")
    limits.check(0, headers)
    records, index = [], 0
    while True:
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error as exc:
            index += 1
            records.append(RawRecord(index, {"row": index + 1}, None, f"MALFORMED_ROW: {exc}"))
            limits.check(index, headers)
            continue
        if not row or all(not cell.strip() for cell in row):
            continue
        index += 1
        limits.check(index, headers)
        pointer = {"row": reader.line_num}
        if len(row) != len(headers):
            records.append(RawRecord(index, pointer, None,
                                     f"COLUMN_COUNT_MISMATCH: expected {len(headers)}, found {len(row)}"))
        else:
            records.append(RawRecord(index, pointer, dict(zip(headers, row))))
    return ParsedSource("CSV" if delimiter == "," else "TSV", headers, records)


def _unique_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate field '{key}'")
        out[key] = value
    return out


def _reject_constant(token):
    raise ValueError(f"non-finite number {token}")


def _json(text, limits) -> ParsedSource:
    try:
        data = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise InvalidSource(f"Malformed JSON: {str(exc)[:120]}") from None
    if isinstance(data, dict):
        lists = [k for k, v in data.items() if isinstance(v, list) and v and all(isinstance(i, dict) for i in v)]
        data = data[lists[0]] if len(lists) == 1 else [data]
    if not isinstance(data, list) or not data:
        raise InvalidSource("JSON evidence must be a non-empty array of records")
    records, headers = [], {}
    for index, item in enumerate(data, 1):
        limits.check(index, headers)
        if not isinstance(item, dict) or not item:
            records.append(RawRecord(index, {"item": index}, None, "NOT_AN_OBJECT"))
            continue
        try:
            flat = _flatten(item)
        except ValueError as exc:
            records.append(RawRecord(index, {"item": index}, None, f"UNSUPPORTED_STRUCTURE: {exc}"))
            continue
        for key in flat:
            headers.setdefault(key, None)
        records.append(RawRecord(index, {"item": index}, flat))
    limits.check(len(records), headers)
    return ParsedSource("JSON", list(headers), records)


def _jsonl(text, limits) -> ParsedSource:
    records, headers, index = [], {}, 0
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        index += 1
        limits.check(index, headers)
        try:
            item = json.loads(line, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
            if not isinstance(item, dict) or not item:
                raise ValueError("line is not a JSON object")
            flat = _flatten(item)
        except (ValueError, RecursionError) as exc:
            records.append(RawRecord(index, {"line": line_no}, None, f"MALFORMED_JSON_LINE: {str(exc)[:120]}"))
            continue
        for key in flat:
            headers.setdefault(key, None)
        records.append(RawRecord(index, {"line": line_no}, flat))
    if not records:
        raise InvalidSource("JSON Lines evidence contains no records")
    return ParsedSource("JSONL", list(headers), records)


def _xlsx(raw, limits, max_uncompressed) -> ParsedSource:
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
        infos = archive.infolist()
    except (zipfile.BadZipFile, ValueError):
        raise InvalidSource("Corrupt XLSX container") from None
    names = {i.filename for i in infos}
    if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
        raise InvalidSource("Not an Office Open XML workbook")
    if len(infos) > 10_000:
        raise InvalidSource("Workbook has too many parts")
    total = 0
    for info in infos:
        if info.filename.startswith("/") or ".." in info.filename.split("/"):
            raise InvalidSource("Workbook part has an unsafe path")
        lowered = info.filename.lower()
        if "vbaproject" in lowered or "/activex/" in lowered or "externallink" in lowered:
            raise InvalidSource("Workbooks with macros, binary parts or external links are not accepted")
        total += info.file_size
        if info.compress_size and info.file_size / info.compress_size > 200:
            raise InvalidSource("Workbook compression ratio indicates a decompression bomb")
    if total > max_uncompressed:
        raise InvalidSource("Workbook exceeds the uncompressed size limit")
    try:
        import openpyxl
    except ImportError:  # pragma: no cover - dependency is declared in requirements.txt
        raise InvalidSource("XLSX support requires openpyxl") from None
    try:
        workbook = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True, keep_links=False)
        formulas = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
    except Exception as exc:  # openpyxl raises many types for malformed parts
        raise InvalidSource(f"Unreadable workbook: {type(exc).__name__}") from None
    try:
        sheets = [ws for ws in workbook.worksheets if ws.sheet_state == "visible"]
        if not sheets:
            raise InvalidSource("Workbook has no visible worksheet")
        records, headers, notes, index = [], None, [], 0
        for ws in sheets:
            # Cached values are used; a formula without a cached value is kept as literal text.
            formula_rows = formulas[ws.title].iter_rows(values_only=True)
            rows = (tuple(v if v is not None else (f if isinstance(f, str) and f.startswith("=") else None)
                          for v, f in zip(vals, frm + (None,) * (len(vals) - len(frm))))
                    for vals, frm in zip(ws.iter_rows(values_only=True), formula_rows))
            sheet_headers = None
            for row_no, row in enumerate(rows, 1):
                if all(v is None or str(v).strip() == "" for v in row):
                    continue
                if sheet_headers is None:
                    sheet_headers = [str(v).strip() if v is not None else "" for v in row]
                    while sheet_headers and not sheet_headers[-1]:
                        sheet_headers.pop()
                    if (not sheet_headers or any(not h for h in sheet_headers)
                            or len(set(sheet_headers)) != len(sheet_headers)):
                        raise InvalidSource(f"Sheet '{ws.title}' needs unique, non-empty headers")
                    if headers is None:
                        headers = sheet_headers
                    elif sheet_headers != headers:
                        notes.append(f"sheet '{ws.title}' skipped: headers differ from first sheet")
                        break
                    limits.check(0, headers)
                    continue
                index += 1
                limits.check(index, headers)
                values = list(row[:len(headers)]) + [None] * (len(headers) - len(row))
                extra = [v for v in row[len(headers):] if v not in (None, "")]
                pointer = {"sheet": ws.title, "row": row_no}
                if extra:
                    records.append(RawRecord(index, pointer, None, "VALUES_BEYOND_HEADER_COLUMNS"))
                    continue
                if any(isinstance(v, str) and v.startswith("=") for v in values):
                    notes.append("formula text kept as literal data, never evaluated")
                try:
                    records.append(RawRecord(index, pointer, {h: _scalar(v) for h, v in zip(headers, values)}))
                except ValueError as exc:
                    records.append(RawRecord(index, pointer, None, f"INVALID_CELL: {exc}"))
        if headers is None:
            raise InvalidSource("Workbook contains no data")
        return ParsedSource("XLSX", headers, records, sorted(set(notes)))
    finally:
        workbook.close()
        formulas.close()


# --------------------------------------------------------------------- logs
_RFC5424 = re.compile(r"^<(?P<pri>\d{1,3})>1 (?P<timestamp>\S+) (?P<hostname>\S+) (?P<app>\S+) "
                      r"(?P<procid>\S+) (?P<msgid>\S+) (?P<sd>-|\[.*?\])\s?(?P<message>.*)$")
_RFC3164 = re.compile(r"^(?:<(?P<pri>\d{1,3})>)?(?P<timestamp>[A-Z][a-z]{2}\s+\d{1,2} \d{2}:\d{2}:\d{2}) "
                      r"(?P<hostname>\S+) (?P<app>[^:\[\s]+)(?:\[(?P<procid>\d+)\])?: (?P<message>.*)$")
_COMBINED = re.compile(r'^(?P<source_ip>\S+) (?P<ident>\S+) (?P<username>\S+) \[(?P<timestamp>[^\]]+)\] '
                       r'"(?P<method>[A-Z]+) (?P<url>\S+) (?P<protocol>[^"]+)" (?P<status>\d{3}) '
                       r'(?P<bytes>\d+|-)(?: "(?P<referrer>[^"]*)" "(?P<user_agent>[^"]*)")?$')
_KV = re.compile(r'(?P<key>[A-Za-z_][\w.\-]*)=(?P<value>"(?:[^"\\]|\\.)*"|\S*)')
_LOG_PATTERNS = (("RFC5424", _RFC5424), ("COMBINED", _COMBINED), ("RFC3164", _RFC3164))


def parse_log_line(line: str):
    for name, pattern in _LOG_PATTERNS:
        match = pattern.match(line)
        if match:
            fields = {k: v for k, v in match.groupdict().items() if v not in (None, "-")}
            if name == "COMBINED":
                fields["action"] = fields.get("status")
            if name.startswith("RFC") and "message" in fields:
                fields.update({k: v for k, v in _kv(fields["message"]).items() if k not in fields})
            return name, fields
    pairs = _kv(line)
    if len(pairs) >= 2:
        return "KEY_VALUE", pairs
    return None, None


def _kv(text):
    out = {}
    for match in _KV.finditer(text):
        value = match.group("value")
        if value.startswith('"') and value.endswith('"'):
            value = bytes(value[1:-1], "utf-8").decode("unicode_escape", errors="replace")
        out.setdefault(match.group("key"), value)
    return out


def _log(text, limits) -> ParsedSource:
    records, headers, index, kinds = [], {}, 0, set()
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        index += 1
        limits.check(index, headers)
        if len(line) > 16_384:
            records.append(RawRecord(index, {"line": line_no}, None, "LINE_TOO_LONG"))
            continue
        kind, fields = parse_log_line(line)
        if kind is None:
            records.append(RawRecord(index, {"line": line_no}, None, "UNRECOGNIZED_LOG_LINE"))
            continue
        kinds.add(kind)
        for key in fields:
            headers.setdefault(key, None)
        limits.check(index, headers)
        records.append(RawRecord(index, {"line": line_no}, fields, log_format=kind))
    if not records:
        raise InvalidSource("Log evidence contains no lines")
    if not kinds:
        raise InvalidSource("No supported log format recognized (syslog, combined access log, key=value)")
    return ParsedSource("LOG", list(headers), records, [f"log formats: {', '.join(sorted(kinds))}"])


def parse_source(source_name: str, raw: bytes, *, max_records: int, max_columns: int,
                 max_xlsx_uncompressed: int) -> ParsedSource:
    fmt = detect_format(source_name, raw)
    limits = _Limits(max_records, max_columns)
    if fmt == "XLSX":
        return _xlsx(raw, limits, max_xlsx_uncompressed)
    text = _text(raw)
    if not text.strip():
        raise InvalidSource("Evidence source is empty")
    if fmt == "CSV":
        return _delimited(text, ",", limits)
    if fmt == "TSV":
        return _delimited(text, "\t", limits)
    if fmt == "JSON":
        return _json(text, limits)
    if fmt == "JSONL":
        return _jsonl(text, limits)
    return _log(text, limits)
