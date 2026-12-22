"""Reading and writing the list."""

from __future__ import annotations

import csv
import hashlib
import io
from collections import Counter
import re
from dataclasses import dataclass, field, replace
from pathlib import Path


# A cell holding a fetched page can be far longer than csv's 131,072 default,
# and ListMason must be able to read its own output back in.
csv.field_size_limit(2**31 - 1)


class TableError(Exception):
    pass


@dataclass
class Table:
    headers: list[str]
    rows: list[dict[str, str]]
    path: Path
    sha256: str = ""  # of the file's bytes: a sample vouches for this list only
    # Each row's line in the file, when rows were left out (duplicates); otherwise
    # row i is line i + 2, the header being line 1.
    lines: list[int] = field(default_factory=list)
    duplicates: int = 0  # rows left out as repeats of an earlier row
    dedupe: list[str] = field(default_factory=list)

    def line(self, i: int) -> int:
        return self.lines[i] if self.lines else i + 2


_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://")


def dedupe_value(text: str) -> str:
    """The form two values are compared in: case and spacing ignored, and a web
    address without its scheme, "www.", or a trailing slash."""
    value = " ".join(text.split()).casefold()
    if _SCHEME.match(value) or value.startswith("www."):
        value = _SCHEME.sub("", value).removeprefix("www.").rstrip("/")
    return value


def dedupe(table: Table, columns: list[str]) -> Table:
    """The table without rows that repeat an earlier row in the columns named. A row
    whose columns are all empty is never a repeat. The first row of each is kept."""
    if not columns:
        return table
    missing = [c for c in columns if c not in table.headers]
    if missing:
        raise TableError(f"dedupe names column(s) not in the list: {', '.join(missing)}. "
                         f"Headers: {', '.join(table.headers)}")
    seen: set[tuple[str, ...]] = set()
    rows, lines = [], []
    for i, row in enumerate(table.rows):
        value = tuple(dedupe_value(row.get(c, "")) for c in columns)
        if any(value):
            if value in seen:
                continue
            seen.add(value)
        rows.append(row)
        lines.append(table.line(i))
    return replace(table, rows=rows, lines=lines, duplicates=table.duplicates + len(table.rows) - len(rows),
                   dedupe=list(columns))


def text_of(raw: bytes, name: str) -> str:
    """A list's text. Refuses what is not UTF-8 text, saying how to fix it."""
    # utf-8-sig: exports from spreadsheets often start with a byte-order mark,
    # which would otherwise become part of the first header.
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise TableError(
            f"{name} is not UTF-8 (byte {exc.start}). Re-save it as a UTF-8 CSV; "
            "guessing the encoding would silently corrupt names with accents."
        ) from exc
    if "\0" in text:
        raise TableError(f"{name} is not a text file; export the list as a CSV")
    return text


def with_commas(text: str) -> str:
    """The same list with commas between its columns. Spreadsheets in much of Europe
    save a CSV with semicolons, and some tools use tabs."""
    first = text.split("\n", 1)[0]
    # The mark that splits the header into the most columns; commas when it is a draw.
    mark = max(",;\t", key=lambda m: len(next(csv.reader([first], delimiter=m), [])))
    if mark == ",":
        return text
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator="\n").writerows(csv.reader(io.StringIO(text, newline=""), delimiter=mark))
    return out.getvalue()


def read(path: Path) -> Table:
    if not path.is_file():
        raise TableError(f"list not found: {path}")
    raw_bytes = path.read_bytes()
    text = text_of(raw_bytes, path.name)
    with io.StringIO(text, newline="") as handle:
        reader = csv.DictReader(handle)
        headers = [h for h in (reader.fieldnames or []) if h is not None]
        if not headers:
            raise TableError(f"{path.name} has no header row")
        duplicates = [h for h, n in Counter(headers).items() if n > 1]
        if duplicates:
            raise TableError(f"{path.name} repeats header(s): {', '.join(duplicates)}")
        rows = []
        for raw in reader:
            row = {h: (raw.get(h) or "").strip() for h in headers}
            if any(row.values()):
                rows.append(row)
    if not rows:
        raise TableError(f"{path.name} has no data rows")
    return Table(headers=headers, rows=rows, path=path, sha256=hashlib.sha256(raw_bytes).hexdigest())


def row_keys(table: Table, key_column: str | None) -> list[str]:
    """One unique key per row. Without a key column the row number is the key.

    A key that is not unique halts the run. This is deliberate: a list keyed on
    a value shared by many rows once made every prospect receive the research
    for whichever company happened to be fetched last.
    """
    if key_column is None:
        return [str(i + 1) for i in range(len(table.rows))]
    keys = [row[key_column].strip().lower() for row in table.rows]
    blank = sum(1 for k in keys if not k)
    if blank:
        raise TableError(f"{blank} row(s) have an empty '{key_column}', which is the key column")
    repeated = [k for k, n in Counter(keys).items() if n > 1]
    if repeated:
        shown = ", ".join(repeated[:5])
        raise TableError(
            f"key column '{key_column}' is not unique: {len(repeated)} value(s) repeat "
            f"(e.g. {shown}). Dedupe the list or choose another key."
        )
    return keys


def write(path: Path, headers: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({h: row.get(h, "") for h in headers})
