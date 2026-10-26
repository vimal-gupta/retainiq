"""Reading an uploaded CSV safely: size and row limits, encoding, delimiter, header names. No row semantics here."""
import csv
import io
import re
from dataclasses import dataclass, field

MAX_BYTES = 5_000_000
MAX_ROWS = 20_000
MAX_CELL = 2_000
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass
class Problem:
    file: str
    line: int | None
    field: str | None
    message: str
    severity: str = "error"          # error blocks the import; warning does not

    def as_dict(self) -> dict:
        return {"file": self.file, "line": self.line, "field": self.field, "message": self.message, "severity": self.severity}


@dataclass
class Table:
    name: str
    rows: list[dict] = field(default_factory=list)      # each row: {"_line": n, column: value, ...}; values are stripped strings
    problems: list[Problem] = field(default_factory=list)


def decode(raw: bytes) -> tuple[str, str | None]:
    """UTF-8 (with or without BOM); Excel's legacy encoding as a fallback. Returns (text, warning)."""
    try:
        return raw.decode("utf-8-sig"), None
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace"), "The file is not UTF-8; it was read as Windows-1252. Check that accented names look right."


def normalise_header(h: str) -> str:
    return re.sub(r"[\s\-]+", "_", (h or "").strip().lower().lstrip("﻿"))


def clean(value) -> str:
    return CONTROL.sub("", (value or "").strip())[:MAX_CELL]


def read_table(name: str, raw: bytes | None, required: tuple[str, ...], optional: tuple[str, ...]) -> Table:
    t = Table(name)
    if raw is None:
        return t
    if len(raw) > MAX_BYTES:
        t.problems.append(Problem(name, None, None, f"The file is larger than {MAX_BYTES // 1_000_000} MB."))
        return t
    text, warning = decode(raw)
    if warning:
        t.problems.append(Problem(name, None, None, warning, "warning"))
    if not text.strip():
        t.problems.append(Problem(name, None, None, "The file is empty."))
        return t
    first = text.splitlines()[0]
    delimiter = max((",", ";", "\t"), key=first.count)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = [normalise_header(h) for h in next(reader)]
    except StopIteration:
        t.problems.append(Problem(name, None, None, "The file has no header row."))
        return t
    missing = [c for c in required if c not in header]
    if missing:
        t.problems.append(Problem(name, 1, None, f"Missing required column(s): {', '.join(missing)}. Expected: {', '.join(required + optional)}."))
        return t
    if len(set(header)) != len(header):
        t.problems.append(Problem(name, 1, None, "Two columns have the same name."))
        return t
    for h in header:
        if h and h not in required and h not in optional:
            t.problems.append(Problem(name, 1, h, f"Column '{h}' is not recognised and was ignored.", "warning"))
    n = 0
    try:
        for line_no, cells in enumerate(reader, start=2):
            if not any(c.strip() for c in cells):
                continue
            n += 1
            if n > MAX_ROWS:
                t.problems.append(Problem(name, line_no, None, f"More than {MAX_ROWS:,} rows. Split the file."))
                t.rows.clear()
                return t
            if len(cells) > len(header):
                t.problems.append(Problem(name, line_no, None, "This row has more values than there are columns."))
                continue
            row = {"_line": line_no}
            row.update({h: clean(cells[i]) if i < len(cells) else "" for i, h in enumerate(header) if h})
            t.rows.append(row)
    except csv.Error as e:
        t.problems.append(Problem(name, None, None, f"The file is not valid CSV: {e}"))
        t.rows.clear()
    return t
