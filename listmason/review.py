"""Human review of a run, as a table that can leave ListMason and come back.

ListMason has no screen. A reviewer looks at a sample wherever a table can be
shown: a shared spreadsheet beside the chat, or a CSV. This module is the two
ends of that trip.

    export  a run -> a small table: a row number, the context columns the
            reviewer needs, the columns the run produced, and two empty
            columns, ``decision`` and ``note``.
    apply   the table as it came back -> what the reviewer did, recorded and
            made to stick.

What a reviewer can do, and what each does:
    edit a cell          the edit replaces that cell in every later run
    decision = reject    that row's produced cells are blanked in later runs,
                         for as long as the run would produce the same text
    decision = approve   recorded
    note                 recorded beside the row

The table carries a row number and never the row key unless you ask for it, so
a list keyed on email addresses can be reviewed without the addresses leaving
the machine.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from pathlib import Path

ROW, DECISION, NOTE = "row", "decision", "note"
OVERRIDES = "overrides.json"
TABLE = "review-table.csv"
LABELS = "review-labels.json"
RECORD = "review.json"

_APPROVE = {"approve", "approved", "yes", "y", "ok", "good", "keep", "✓", "✔"}
_REJECT = {"reject", "rejected", "no", "n", "bad", "drop", "x", "✗", "✘"}


class ReviewError(Exception):
    pass


def _load_run(run_dir: Path) -> tuple[dict, list[dict], dict[int, str]]:
    """The run's summary, its output rows, and row number -> row key."""
    try:
        summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
        with (run_dir / "output.csv").open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        keys: dict[int, str] = {}
        with (run_dir / "cells.jsonl").open(encoding="utf-8") as handle:
            for line in handle:
                cell = json.loads(line)
                keys.setdefault(int(cell["row"]), str(cell["key"]))
    except (OSError, ValueError, KeyError) as exc:
        raise ReviewError(f"not a run folder: {run_dir} ({exc})") from exc
    numbers = sorted(keys)
    if len(numbers) != len(rows):
        raise ReviewError(f"{run_dir} is inconsistent: {len(rows)} output rows, {len(numbers)} logged rows")
    for number, row in zip(numbers, rows):
        row[ROW] = str(number)
    return summary, rows, keys


def export(run_dir: Path, show: list[str] | None = None, columns: list[str] | None = None,
           labels: dict[str, str] | None = None) -> dict:
    """Write the review table into the run folder and return it.

    ``labels`` maps a column to the heading the reviewer should see, because
    ``opener_flags`` means nothing to someone who did not write the spec. The
    mapping is saved beside the table, so ``apply`` reads the plain headings back.
    """
    summary, rows, _ = _load_run(run_dir)
    available = [h for h in (rows[0].keys() if rows else []) if h != ROW]
    produced = [c for c in summary.get("new_columns", []) if c in available]
    reviewed = columns if columns else produced
    context = show or []
    missing = [c for c in context + reviewed if c not in available]
    if missing:
        raise ReviewError(f"no such column(s) in the run: {', '.join(missing)}. Available: {', '.join(available)}")
    clash = [c for c in context + reviewed if c in (ROW, DECISION, NOTE)]
    if clash:
        raise ReviewError(f"column name(s) reserved by the review table: {', '.join(clash)}")

    headers = [ROW] + context + [c for c in reviewed if c not in context] + [DECISION, NOTE]
    table = [[row.get(h, "") for h in headers[:-2]] + ["", ""] for row in rows]
    labels = {k: v.strip() for k, v in (labels or {}).items()}
    unknown = [c for c in labels if c not in headers]
    if unknown:
        raise ReviewError(f"labels given for column(s) not in the table: {', '.join(unknown)}")
    columns_as_shown = [labels.get(h, h) for h in headers]
    if len(set(columns_as_shown)) != len(columns_as_shown) or not all(columns_as_shown):
        raise ReviewError("labels must be non-empty and must not repeat or collide with another heading")
    (run_dir / LABELS).write_text(json.dumps({labels[h]: h for h in headers if h in labels},
                                             indent=2, ensure_ascii=False), encoding="utf-8")
    column_names, headers = headers, columns_as_shown
    with (run_dir / TABLE).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(table)
    return {
        "run_dir": str(run_dir),
        "spec": summary.get("spec"),
        "mode": summary.get("mode"),
        "headers": headers,
        "columns": column_names,
        "rows": table,
        "editable": [labels.get(c, c) for c in reviewed if c not in context],
        "context": [labels.get(c, c) for c in context],
        "table_csv": str(run_dir / TABLE),
        "how_to_review": (
            f"Set {labels.get(DECISION, DECISION)} to approve or reject on each row. Edit any cell in "
            f"{', '.join(labels.get(c, c) for c in reviewed if c not in context)} to correct it. "
            f"Use {labels.get(NOTE, NOTE)} for anything the next run should know. "
            f"Leave the {labels.get(ROW, ROW)} column alone."
        ),
    }


def _read_table(source: str | Path) -> tuple[list[str], list[dict]]:
    path = Path(source)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ReviewError(f"cannot read the reviewed table: {path} ({exc})") from exc
    if path.suffix.lower() == ".json":
        try:
            data = json.loads(text)
            headers = [str(h) for h in data["headers"]]
            return headers, [dict(zip(headers, ("" if v is None else str(v) for v in row))) for row in data["rows"]]
        except (ValueError, KeyError, TypeError) as exc:
            raise ReviewError(f"{path.name} is not a table with headers and rows ({exc})") from exc
    reader = csv.DictReader(io.StringIO(text, newline=""))
    headers = [h for h in (reader.fieldnames or []) if h]
    return headers, [{h: (row.get(h) or "") for h in headers} for row in reader]


def _decision(raw: str) -> str | None:
    """approve, reject, "" (undecided), or None when the word is not understood."""
    word = raw.strip().lower().rstrip(".!")
    if not word:
        return ""
    if word in _APPROVE:
        return "approve"
    if word in _REJECT:
        return "reject"
    return None


def load_overrides(out_root: Path) -> dict:
    path = out_root / OVERRIDES
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def apply(run_dir: Path, source: str | Path, verdict: str | None = None, reviewer: str = "") -> dict:
    """Record what the reviewer did to the exported table, and make it stick."""
    summary, rows, keys = _load_run(run_dir)
    original = {row[ROW]: row for row in rows}
    headers, reviewed_rows = _read_table(source)
    try:
        shown_as = json.loads((run_dir / LABELS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        shown_as = {}
    if shown_as:  # the reviewer saw plain headings; turn them back into column names
        headers = [shown_as.get(h, h) for h in headers]
        reviewed_rows = [{shown_as.get(h, h): v for h, v in row.items()} for row in reviewed_rows]
    if ROW not in headers:
        raise ReviewError(f'the reviewed table has no "{ROW}" column, so its rows cannot be matched to the run')
    if verdict not in (None, "go", "stop"):
        raise ReviewError('verdict must be "go" or "stop"')

    produced = set(summary.get("new_columns", []))
    comparable = [h for h in headers if h in produced]
    problems: list[str] = []
    decisions: dict[str, dict] = {}
    edits: list[dict] = []
    seen: set[str] = set()

    for row in reviewed_rows:
        number = row.get(ROW, "").strip()
        # A spreadsheet may hand a row number back as 12.0.
        if number.endswith(".0") and number[:-2].isdigit():
            number = number[:-2]
        if not number and not any(v.strip() for v in row.values()):
            continue  # an empty line at the bottom of a sheet
        if number not in original:
            problems.append(f'row "{number or "(blank)"}" is not in this run')
            continue
        if number in seen:
            problems.append(f"row {number} appears twice")
            continue
        seen.add(number)
        decision = _decision(row.get(DECISION, ""))
        if decision is None:
            problems.append(f'row {number}: decision "{row.get(DECISION, "").strip()}" is not approve or reject')
            decision = ""
        decisions[number] = {"decision": decision, "note": row.get(NOTE, "").strip()}
        for column in comparable:
            before, after = original[number].get(column, ""), row.get(column, "")
            if " ".join(after.split()) != " ".join(before.split()):
                edits.append({"row": number, "column": column, "was": before, "now": after.strip()})
    if problems:
        raise ReviewError("; ".join(problems[:12]) + (f"; and {len(problems) - 12} more" if len(problems) > 12 else ""))

    # What sticks. Keyed by the row's real key, which never left this machine.
    out_root = run_dir.parent
    overrides = load_overrides(out_root)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for edit in edits:
        entry = overrides.setdefault(keys[int(edit["row"])], {})
        entry[edit["column"]] = {"kind": "edit", "value": edit["now"], "was": edit["was"],
                                 "spec_hash": summary.get("spec_hash"), "at": stamp}
    edited = {(e["row"], e["column"]) for e in edits}
    rejected_cells = 0
    for number, info in decisions.items():
        if info["decision"] != "reject":
            continue
        entry = overrides.setdefault(keys[int(number)], {})
        for column in comparable:
            if (number, column) in edited or not original[number].get(column, "").strip():
                continue
            # Blank it for as long as the run would write the same text again. A
            # new prompt that writes something else gets a fresh hearing.
            entry[column] = {"kind": "reject", "value": "", "was": original[number][column],
                             "spec_hash": summary.get("spec_hash"), "at": stamp}
            rejected_cells += 1
    overrides = {key: entry for key, entry in overrides.items() if entry}
    if overrides:
        (out_root / OVERRIDES).write_text(json.dumps(overrides, indent=2, ensure_ascii=False), encoding="utf-8")

    counts = {name: sum(1 for d in decisions.values() if d["decision"] == value)
              for name, value in (("approved", "approve"), ("rejected", "reject"), ("undecided", ""))}
    counts["undecided"] += len(original) - len(decisions)
    record = {
        "run_dir": str(run_dir),
        "spec": summary.get("spec"),
        "spec_hash": summary.get("spec_hash"),
        "list_sha256": summary.get("list_sha256"),
        "reviewed_at": stamp,
        "reviewer": reviewer,
        # "go" is the list owner's word that the full run may start. It is never
        # inferred from the row decisions.
        "verdict": verdict,
        "rows": len(original),
        **counts,
        "edits": edits,
        "rejected_cells_blanked": rejected_cells,
        # Every row's decision, so a reader can show the review as it stands.
        "decisions": {n: d["decision"] for n, d in sorted(decisions.items(), key=lambda kv: int(kv[0]))},
        "notes": [{"row": n, "note": d["note"]} for n, d in sorted(decisions.items(), key=lambda kv: int(kv[0]))
                  if d["note"]],
        "overrides_file": str(out_root / OVERRIDES) if overrides else None,
    }
    (run_dir / RECORD).write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return record


def verdict_for(run_dir: Path) -> str | None:
    """The owner's recorded verdict on a run: "go", "stop", or None."""
    try:
        return json.loads((run_dir / RECORD).read_text(encoding="utf-8")).get("verdict")
    except (OSError, ValueError):
        return None
