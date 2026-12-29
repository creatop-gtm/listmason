"""The table app's server: ``listmason open FOLDER``.

A small JSON API over one folder of specs and their run folders, plus the
built front end in ``app/dist``. It listens on 127.0.0.1 only. Files stay the
record: runs are read from their folders, and review decisions go through
``review.apply``, the same path the command line uses.

    GET  /api/workspace                 the folder's tables and their runs
    GET  /api/run?table=T&run=R         one run: columns, rows, cells, review
    POST /api/review?table=T&run=R      one row's decision, note, or edited text, or one decision for several rows
    GET  /api/spec?table=T              the spec's columns as written, for editing
    POST /api/column?table=T            change one column (update, insert, delete), checked first
    POST /api/sample?table=T            start a sample of the table on its list
    GET  /api/job?table=T               how that sample is going
    GET  /api/live?table=T              the cells of the run that is going, so far
    GET  /api/watch                     which tables are running, and a stamp that changes with any new run or table
    POST /api/stop?table=T              ask the run that is going to stop after the cells in progress
    POST /api/table                     a new table: a list uploaded, a spec with no columns yet
    POST /api/folder                    a new, empty folder for tables
    POST /api/move                      a table, with its runs, into another folder
    POST /api/reveal?table=T            the table's folder opened in Finder or File Explorer
    POST /api/dedupe?table=T            which columns make a row a duplicate (left out of runs)
    POST /api/send/plan?table=T         what sending a run's rows to an Apollo sequence or an Instantly campaign
                                        would do, read back, nothing sent
    POST /api/send?table=T              the rows added to the sequence or campaign, on the person's click
    GET  /api/full?table=T              what a full run of the table needs, and what it would cost
    POST /api/full?table=T              the owner's go and cap recorded, and the full run started
    GET  /api/download?table=T&run=R    a run's results as a CSV, ready for a sending tool

A table is a spec with runs, or a spec that names its own list (``list =
"file.csv"``), which is how a table made in the app exists before its first run.
"""

from __future__ import annotations

import contextlib
import csv
import getpass
import hashlib
import io
import json
import os
import re
import threading
import tomllib
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import subprocess
import sys
import time

from datetime import datetime, timezone

from . import credits, env, review, runner, spec_edit, table as tables, updates
from .columns import registry
from .review import DECISION, NOTE, ROW, ReviewError
from .spec import SpecError, load as load_spec, shipped_pricing
from .template import references

DIST = Path(__file__).with_name("app") / "dist"


def code_stamp() -> int:
    """When the code this server would run last changed: its Python files and the
    built page. `listmason app` compares it with a running server's to know whether
    that server is out of date."""
    package = Path(__file__).parent
    files = [*package.rglob("*.py"), DIST / "index.html"]
    return int(max((f.stat().st_mtime for f in files if f.is_file()), default=0))


CODE_AT_START = code_stamp()
APP_REVIEW = "app-review.json"  # the review table as the app last wrote it
_LOCK = threading.RLock()       # one review write at a time, and no reading in the middle of one
_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
          ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".json": "application/json",
          ".woff2": "font/woff2", ".png": "image/png", ".ico": "image/x-icon"}


class NotFound(Exception):
    pass


# ---------------------------------------------------------------------------
# Reading the folder
# ---------------------------------------------------------------------------

def _spec_name(path: Path) -> str | None:
    try:
        with path.open("rb") as handle:
            name = tomllib.load(handle).get("name")
    except (OSError, tomllib.TOMLDecodeError):
        return None
    if not isinstance(name, (str, type(None))):
        return None
    # The same rule as the spec loader: no name means the file's own name.
    return name.strip() if isinstance(name, str) and name.strip() else path.stem


def _declared_list(path: Path) -> Path | None:
    """The list a spec names itself (``list = "file.csv"``), when that file exists."""
    try:
        with path.open("rb") as handle:
            written = tomllib.load(handle).get("list")
    except (OSError, tomllib.TOMLDecodeError):
        return None
    if not isinstance(written, str) or not written.strip():
        return None
    target = Path(written).expanduser()
    target = target if target.is_absolute() else path.parent / target
    return target if target.is_file() else None


SPEC_DEPTH = 3  # folders below the opened one where specs are looked for


def _specs(folder: Path) -> list[Path]:
    """Spec files in the folder and up to SPEC_DEPTH folders below it. A runs/
    folder holds run folders, and a folder starting with "_" or "." is put away."""
    found = []
    for depth in range(SPEC_DEPTH + 1):
        for path in folder.glob("/".join(["*"] * depth + ["*.toml"])):
            parts = path.relative_to(folder).parts[:-1]
            if "runs" in parts or "node_modules" in parts or any(p.startswith(("_", ".")) for p in parts):
                continue
            found.append(path)
    return sorted(found)


def _stamp(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")


def _runs_of(runs_dir: Path) -> list[dict]:
    found = []
    for run_dir in runs_dir.iterdir() if runs_dir.is_dir() else []:
        summary_file = run_dir / "summary.json"
        if not run_dir.is_dir() or not summary_file.is_file():
            continue
        try:
            summary = json.loads(summary_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        list_path = _list_path(summary, run_dir)
        found.append({
            "id": run_dir.name,
            "mode": summary.get("mode"),
            "status": summary.get("status"),
            "started": summary.get("started"),
            "rows": summary.get("rows_processed"),
            "rows_in_list": summary.get("rows_in_list"),
            "cost_usd": summary.get("cost_usd"),
            "list": list_path.name if list_path else Path(str(summary.get("list", ""))).name,
            "reviewed": (run_dir / review.RECORD).is_file(),
            "picked": bool(summary.get("picked_rows")),
        })
    found.sort(key=lambda r: r.get("started") or "", reverse=True)
    return found


def _list_path(summary: dict, run_dir: Path) -> Path | None:
    """The CSV a run read. Newer runs record its full path; older ones only the
    path as typed, so fall back to matching the file's hash in nearby folders."""
    full = summary.get("list_path")
    if full and Path(full).is_file():
        return Path(full)
    wanted = summary.get("list_sha256")
    typed = Path(str(summary.get("list", "")))
    spec_dir = run_dir.parent.parent.parent
    for candidate in [spec_dir / typed.name, *spec_dir.glob("*.csv")]:
        if candidate.is_file() and wanted and hashlib.sha256(candidate.read_bytes()).hexdigest() == wanted:
            return candidate
    return None


def workspace(folder: Path) -> dict:
    """Every spec in the folder, down to three folders deep, that has runs or
    names its own list. Most recent first."""
    found = []
    seen: set[str] = set()
    for spec_path in _specs(folder):
        name = _spec_name(spec_path)
        if not name or name in seen:
            continue
        runs = _runs_of(spec_path.parent / "runs" / name)
        declared = _declared_list(spec_path)
        if not runs and not declared:
            continue
        seen.add(name)
        relative = spec_path.relative_to(folder)
        found.append({"name": name, "spec": relative.as_posix(), "runs": runs,
                      "folder": relative.parts[0] if len(relative.parts) > 1 else "",
                      "list": declared.name if declared else (runs[0]["list"] if runs else ""),
                      "latest": runs[0]["started"] if runs else _stamp(spec_path)})
    found.sort(key=lambda t: t["latest"] or "", reverse=True)
    running = sum(1 for j in _JOBS.values() if j["state"] == "running" and j["process"].poll() is None)
    return {"folder": str(folder), "name": folder.name, "tables": found, "folders": _folders(folder, found),
            "server": {"pid": os.getpid(), "code": CODE_AT_START, "jobs_running": running}}


def _folders(folder: Path, found: list[dict]) -> list[dict]:
    """The folders tables are kept in: each folder directly inside the opened one,
    empty ones too, so a new folder shows before its first table. A folder starting
    with "_" or "." is put away and not shown. Most recently used first."""
    names = {p.name for p in folder.iterdir() if p.is_dir() and _folder_name_ok(p.name)}
    names |= {t["folder"] for t in found}
    listed = []
    for name in names:
        inside = [t for t in found if t["folder"] == name]
        listed.append({"name": name, "tables": len(inside),
                       "latest": max((t["latest"] or "" for t in inside), default="")
                       or (_stamp(folder / name) if name else "")})
    listed.sort(key=lambda f: (f["latest"] or "", f["name"]), reverse=True)
    return listed


def _folder_name_ok(name: str) -> bool:
    return bool(name) and not name.startswith(("_", ".")) and name not in ("runs", "node_modules")


def _find_run(folder: Path, table: str, run: str) -> tuple[Path, Path]:
    """(spec path, run folder), only for a table and run the folder really has."""
    for spec_path in _specs(folder):
        if _spec_name(spec_path) != table:
            continue
        run_dir = spec_path.parent / "runs" / table / run
        known = {r["id"] for r in _runs_of(spec_path.parent / "runs" / table)}
        if run in known and run_dir.is_dir():
            return spec_path, run_dir
    raise NotFound(f"no run {run!r} for table {table!r}")


def _columns(run_dir: Path) -> list[dict]:
    resolved = run_dir / "spec.resolved.json"
    if resolved.is_file():
        return json.loads(resolved.read_text(encoding="utf-8"))["columns"]
    with (run_dir / "spec.toml").open("rb") as handle:
        return tomllib.load(handle).get("column", [])


def _review_state(run_dir: Path) -> dict[str, dict]:
    """Row number -> {decision, note, edits}, from the newest source there is."""
    state: dict[str, dict] = {}
    table = None
    app_file = run_dir / APP_REVIEW
    if app_file.is_file():
        with _LOCK:  # a save empties this file before it fills it
            table = json.loads(app_file.read_text(encoding="utf-8"))
    else:
        saved = sorted(run_dir.glob("reviewed*.json"), key=lambda p: p.stat().st_mtime)
        if saved:
            table = json.loads(saved[-1].read_text(encoding="utf-8"))
    if table and isinstance(table.get("headers"), list):
        headers = table["headers"]
        for values in table.get("rows", []):
            row = dict(zip(headers, values))
            number = str(row.get(ROW, "")).removesuffix(".0")
            edits = {h: v for h, v in row.items() if h not in (ROW, DECISION, NOTE)}
            state[number] = {"decision": row.get(DECISION) or "", "note": row.get(NOTE) or "", "values": edits}
        return state
    record = run_dir / review.RECORD
    if record.is_file():
        data = json.loads(record.read_text(encoding="utf-8"))
        for number, decision in (data.get("decisions") or {}).items():
            state.setdefault(number, {"decision": decision, "note": "", "values": {}})
        for item in data.get("notes", []):
            state.setdefault(item["row"], {"decision": "", "note": "", "values": {}})["note"] = item["note"]
    return state


LIST_ROWS_SHOWN = 5000  # a list bigger than this shows its first rows until it has run


def _dedupe_of(spec_path: Path) -> list[str]:
    """The spec's dedupe columns, read as written: a new table has no columns, so
    the spec loader would refuse it."""
    with spec_path.open("rb") as handle:
        value = tomllib.load(handle).get("dedupe", [])
    return [value] if isinstance(value, str) else [c for c in value if isinstance(c, str)]


def _listed(spec_path: Path, list_path: Path) -> tables.Table:
    """The list as the table runs it, duplicates left out."""
    listed = tables.read(list_path)
    names = _dedupe_of(spec_path)
    if not names:
        return listed
    from .template import Resolver
    resolver = Resolver(listed.headers)
    return tables.dedupe(listed, [resolver.resolve(c) or c for c in names])


def list_payload(folder: Path, table: str) -> dict:
    """A table that has not run yet: its list, in the same shape as a run, with no steps."""
    spec_path, list_path = _table(folder, table)
    listed = _listed(spec_path, list_path)
    inputs = listed.headers
    first = next((h for h in ("company", "company_name", "name", "domain") if h in inputs), inputs[0])
    shown = list(dict.fromkeys([first, *inputs]))  # nothing has run, so the whole list is the table
    rows = [{"row": listed.line(i), "inputs": row, "cells": {}, "decision": "", "note": "", "edited": None}
            for i, row in enumerate(listed.rows[:LIST_ROWS_SHOWN])]
    return {
        "table": table,
        "run": "",
        "spec_file": spec_path.relative_to(folder).as_posix(),
        "summary": {"mode": "list", "status": "not run", "started": None, "rows_processed": 0,
                    "rows_in_list": len(listed.rows), "duplicates_left_out": listed.duplicates,
                    "dedupe": listed.dedupe, "cost_usd": 0, "projected_full_cost_usd": 0,
                    "max_usd": None, "spec_hash": None},
        "list": list_path.name,
        "inputs": inputs,
        "shown_inputs": shown,
        "outputs": [],
        "steps": [],
        "edit_column": None,
        "rows": rows,
    }


def run_payload(folder: Path, table: str, run: str) -> dict:
    if not run:
        return list_payload(folder, table)
    spec_path, run_dir = _find_run(folder, table, run)
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    with (run_dir / "output.csv").open(newline="", encoding="utf-8") as handle:
        output = list(csv.DictReader(handle))
    cells = [json.loads(line) for line in (run_dir / "cells.jsonl").read_text(encoding="utf-8").split("\n")
             if line.strip()]
    columns = _columns(run_dir)
    produced = summary.get("new_columns", [])
    inputs = [h for h in (output[0].keys() if output else []) if h not in produced]

    # The list columns worth a column in the grid: the ones a step reads, plus a
    # few that say who the row is. Everything else is in the side panel.
    referenced: list[str] = []
    for column in columns:
        for value in column.values():
            if isinstance(value, str):
                for ref in references(value):
                    for part in (ref if isinstance(ref, (list, tuple)) else str(ref).split("|")):
                        name = str(part).strip()
                        if name in inputs and name not in referenced:
                            referenced.append(name)
    first = next((h for h in ("company", "company_name", "name", "domain") if h in inputs), inputs[0] if inputs else None)
    shown = [h for h in [first, "first_name", "title", *referenced] if h and h in inputs]
    shown = list(dict.fromkeys(shown))

    stats = {c["name"]: c for c in summary.get("columns", [])}
    steps = []
    for column in columns:
        config = {k: v for k, v in column.items() if k not in ("name", "type")}
        steps.append({
            "name": column["name"],
            "type": column.get("type", ""),
            "kept": column.get("keep", True) is not False,
            "model": column.get("model"),
            "provider": column.get("provider"),
            "config": config,
            "pricing": credits.pricing(column),
            "stats": stats.get(column["name"], {}),
        })

    by_row: dict[int, dict] = {}
    order: list[int] = []
    for cell in cells:
        number = int(cell["row"])
        if number not in by_row:
            by_row[number] = {}
            order.append(number)
        meta = cell.get("meta") if isinstance(cell.get("meta"), dict) else {}
        by_row[number][cell["column"]] = {
            "value": cell.get("value", ""),
            "fields": cell.get("fields") or {},
            "status": cell.get("status", ""),
            "error": cell.get("error", ""),
            "source": cell.get("source", ""),
            "cost": cell.get("cost_usd") or 0,
            "credits": cell.get("credits") or {},
            "cached": bool(cell.get("cached")),
            "tokens_in": meta.get("input_tokens"),
            "tokens_out": meta.get("output_tokens"),
            "ms": meta.get("elapsed_ms"),
            "chars": meta.get("chars"),
            "truncated": bool(meta.get("truncated")),
            "reviewed": bool(meta.get("reviewed")),
            # A waterfall's trail, each step and what it said: kept for a miss, where the fields are empty.
            "tried": meta.get("tried") if isinstance(meta.get("tried"), list) else None,
        }
    order.sort()
    state = _review_state(run_dir)
    edit = [n for n in [c["name"] for c in columns] if n in produced and stats.get(n, {}).get("type") != "fetch"]
    edit_column = edit[-1] if edit else None
    # The last kept column that is not a judge: the text a reviewer signs off.
    for step in reversed(steps):
        if step["kept"] and step["type"] in ("check", "ai") and "verdict" not in (step["config"].get("fields") or []):
            edit_column = step["name"]
            break

    rows = []
    for number, source in zip(order, output):
        s = state.get(str(number), {})
        run_text = source.get(edit_column, "") if edit_column else ""
        edited = s.get("values", {}).get(edit_column) if edit_column else None
        rows.append({
            "row": number,
            "inputs": source,
            "cells": by_row[number],
            "decision": s.get("decision", ""),
            "note": s.get("note", ""),
            # The reviewer's own text for the signed-off column, when it differs from the run's.
            "edited": edited if edited is not None and " ".join(edited.split()) != " ".join(run_text.split()) else None,
        })
    return {
        "table": table,
        "run": run,
        "spec_file": spec_path.relative_to(folder).as_posix(),
        "summary": {k: summary.get(k) for k in ("mode", "status", "started", "rows_processed", "rows_in_list",
                                                 "cost_usd", "projected_full_cost_usd", "max_usd", "spec_hash",
                                                 "duplicates_left_out", "dedupe",
                                                 "credits", "credit_limits", "credit_names", "stopped_at")},
        "list": (_list_path(summary, run_dir) or Path(str(summary.get("list", "")))).name,
        "inputs": inputs,
        "shown_inputs": shown,
        "outputs": [h for h in (output[0].keys() if output else []) if h in produced],
        "steps": steps,
        "edit_column": edit_column,
        "rows": rows,
    }


_KEEP = object()


def _write_review(run_dir: Path, payload: dict, change: dict | None = None, verdict=_KEEP) -> dict:
    """Write the review as it stands, with one row's change laid over it (or one
    decision for all of its ``rows``), through review.apply. The verdict already recorded is kept unless a new one is given."""
    column = payload["edit_column"]
    change = change or {}
    state = _review_state(run_dir)
    numbers = [str(r["row"]) for r in payload["rows"]]
    texts: dict[str, str] = {}
    if column:
        # Start from the run's own text, then lay every earlier edit over it.
        with (run_dir / "output.csv").open(newline="", encoding="utf-8") as handle:
            output = list(csv.DictReader(handle))
        texts = {n: out.get(column, "") for n, out in zip(numbers, output)}
        for n, s in state.items():
            if column in s.get("values", {}):
                texts[n] = s["values"][column]
    for number in change.get("rows") or []:
        state.setdefault(str(number), {"decision": "", "note": "", "values": {}})["decision"] = change["decision"] or ""
    if "row" in change:
        number = str(change["row"])
        entry = state.setdefault(number, {"decision": "", "note": "", "values": {}})
        if "decision" in change:
            entry["decision"] = change["decision"] or ""
        if "note" in change:
            entry["note"] = str(change["note"] or "")
        if "text" in change and change["text"] is not None:
            texts[number] = str(change["text"])
    headers = [ROW, *([column] if column else []), DECISION, NOTE]
    rows = [[n, *([texts[n]] if column else []), state.get(n, {}).get("decision", ""), state.get(n, {}).get("note", "")]
            for n in numbers]
    table_file = run_dir / APP_REVIEW
    table_file.write_text(json.dumps({"headers": headers, "rows": rows, "run": payload["run"]}, indent=1,
                                     ensure_ascii=False), encoding="utf-8")
    previous = {}
    if (run_dir / review.RECORD).is_file():
        previous = json.loads((run_dir / review.RECORD).read_text(encoding="utf-8"))
    kept = previous.get("verdict") if verdict is _KEEP else verdict
    record = review.apply(run_dir, table_file, verdict=kept, reviewer=previous.get("reviewer") or getpass.getuser())
    if verdict is _KEEP and kept == "go" and previous.get("owner_words"):
        record = _note_go(run_dir, previous.get("reviewer") or "", previous["owner_words"])
    return record


def _note_go(run_dir: Path, reviewer: str, words: str) -> dict:
    """Keep, on the record, who gave the go and in what words."""
    path = run_dir / review.RECORD
    record = json.loads(path.read_text(encoding="utf-8"))
    if reviewer:
        record["reviewer"] = reviewer
    if words:
        record["owner_words"] = words
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return record


def save_review(folder: Path, table: str, run: str, change: dict) -> dict:
    """Apply one row's change, or one decision for several rows, and write the whole
    review through review.apply. Several rows are one write: on a long list each write
    takes most of a second."""
    _, run_dir = _find_run(folder, table, run)
    payload = run_payload(folder, table, run)
    if not payload["edit_column"]:
        raise ReviewError("this run has no column a reviewer can sign off")
    many = change.get("rows")
    if many is not None and (not isinstance(many, list) or not many or set(change) != {"rows", "decision"}):
        raise ReviewError("several rows take one decision, and nothing else")
    known = {str(r["row"]) for r in payload["rows"]}
    for number in many if many is not None else [change.get("row", "")]:
        if str(number) not in known:
            raise ReviewError(f"row {number} is not in this run")
    if change.get("decision", "") not in ("", "approve", "reject", None):
        raise ReviewError("decision must be approve, reject, or empty")
    with _LOCK:
        record = _write_review(run_dir, payload, change)
    return {k: record.get(k) for k in ("approved", "rejected", "undecided", "rejected_cells_blanked")}


def record_go(folder: Path, table: str, run: str, reviewer: str = "", words: str = "") -> dict:
    """The owner's go on a sample, recorded the way `review apply --verdict go` records it.
    Called only on the owner's own click in the app, or by `listmason go` with the words
    they said, which are kept on the record."""
    _, run_dir = _find_run(folder, table, run)
    payload = run_payload(folder, table, run)
    with _LOCK:
        record = _write_review(run_dir, payload, verdict="go")
        if reviewer or words:
            record = _note_go(run_dir, reviewer, words)
    return {k: record.get(k) for k in ("verdict", "reviewer", "reviewed_at", "owner_words")}


# ---------------------------------------------------------------------------
# Editing a table's spec, and running it
# ---------------------------------------------------------------------------

_JOBS: dict[str, dict] = {}


def _slug(text: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")[:60]


NEW_SPEC = """# Made in the ListMason app on {date}. Add columns in the app, or below.
name = "{name}"
list = "{list}"   # the list this table runs on

[budget]
max_usd = 1.00    # the run stops before spending more than this

[sample]
rows = 25
review = true     # the full run waits for your go on a sample

"""


def create_table(folder: Path, name: str, file_name: str, text: str, in_folder: str = "") -> dict:
    """A new table: its own folder with the uploaded list and a spec with no columns yet,
    inside the folder named (which must exist), or else directly in the opened folder."""
    slug = _slug(name or Path(file_name or "").stem)
    if not slug:
        raise ReviewError("give the table a name")
    if any(t["name"] == slug for t in workspace(folder)["tables"]):
        raise ReviewError(f"there is already a table called {slug}")
    parent = folder
    if in_folder:
        if not _folder_name_ok(in_folder) or not (folder / in_folder).is_dir() or "/" in in_folder:
            raise ReviewError(f"there is no folder called {in_folder}")
        parent = folder / in_folder
    home = parent / slug
    if home.exists():
        raise ReviewError(f"{home.name}/ already exists in {parent.name}; choose another name")
    list_name = (_slug(Path(file_name or "").stem) or slug) + ".csv"
    if not isinstance(text, str) or not text.strip():
        raise ReviewError("the file is empty")
    if "\0" in text:
        raise ReviewError("that is not a text file; export the list as a CSV")
    home.mkdir(parents=True)
    try:
        # newline="": as it came, or Windows would double the line endings of a list made there.
        (home / list_name).write_text(tables.with_commas(text), encoding="utf-8", newline="")
        listed = tables.read(home / list_name)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        (home / f"{slug}.toml").write_text(NEW_SPEC.format(date=stamp, name=slug, list=list_name), encoding="utf-8")
    except tables.TableError as exc:
        for leftover in home.iterdir():
            leftover.unlink()
        home.rmdir()
        raise ReviewError(str(exc)) from exc
    return {"table": slug, "spec": (home / f"{slug}.toml").relative_to(folder).as_posix(), "list": list_name,
            "rows": len(listed.rows), "headers": listed.headers}


def create_folder(folder: Path, name: str) -> dict:
    """A new, empty folder for tables."""
    slug = _slug(name)
    if not slug:
        raise ReviewError("give the folder a name")
    if (folder / slug).exists():
        raise ReviewError(f"there is already a folder called {slug}")
    (folder / slug).mkdir()
    return {"folder": slug}


def set_dedupe(folder: Path, table: str, columns: list) -> dict:
    """Which columns make a row a duplicate, written to the spec. Refused while it runs."""
    spec_path, list_path = _table(folder, table)
    if _busy(folder, table):
        raise ReviewError("a run of this table is going; change it when it has finished")
    headers = tables.read(list_path).headers
    unknown = [c for c in columns if c not in headers]
    if unknown:
        raise ReviewError(f"not a column of the list: {', '.join(unknown)}")
    with _LOCK:
        spec_edit.set_dedupe(spec_path, table, list(columns))
        listed = _listed(spec_path, list_path)
    return {"dedupe": list(columns), "duplicates": listed.duplicates, "rows": len(listed.rows)}


def move_table(folder: Path, table: str, to: str) -> dict:
    """Move a table, with its list and every run, into another folder. Only a table
    that has a folder of its own moves: one that shares its folder with other tables
    (as the early SDR rounds do) would leave half of itself behind."""
    spec_path, _ = _table(folder, table)
    if _busy(folder, table):
        raise ReviewError("a run of this table is going; move it when it has finished")
    if not _folder_name_ok(to) or "/" in to or not (folder / to).is_dir():
        raise ReviewError(f"there is no folder called {to}")
    home = spec_path.parent
    if home == folder:
        raise ReviewError(f"{table} sits directly in {folder.name}/, not in a folder of its own")
    if home.parent == folder / to or home == folder / to:
        raise ReviewError(f"{table} is already in {to}")
    specs_here = [p for p in home.glob("*.toml")]
    if len(specs_here) != 1:
        raise ReviewError(f"{table} shares {home.name}/ with {len(specs_here) - 1} other tables, "
                          "so it cannot move on its own")
    target = folder / to / home.name
    if target.exists():
        raise ReviewError(f"{to}/ already has a {home.name}/")
    with _LOCK:
        home.rename(target)
        left = home.parent
        # A folder emptied by the move goes too, unless it is the opened folder.
        if left != folder and left.is_dir() and not any(left.iterdir()):
            left.rmdir()
    _JOBS.pop(table, None)
    return {"table": table, "folder": to, "spec": (target / spec_path.name).relative_to(folder).as_posix()}


def reveal_table(folder: Path, table: str) -> dict:
    """Open the table's folder (its spec, its list, and its runs) in the computer's own
    file manager. The server only ever runs on the person's own computer, so the window
    opens in front of them."""
    home = next((p.parent for p in _specs(folder) if _spec_name(p) == table), None)
    if home is None:
        raise NotFound(f"no table {table!r}")
    try:
        if sys.platform == "win32":
            os.startfile(str(home))
        elif sys.platform == "darwin":  # named, so a folder ending in .app opens as a folder too
            subprocess.run(["open", "-a", "Finder", str(home)], check=True, capture_output=True, timeout=10)
        else:
            subprocess.run(["xdg-open", str(home)], check=True, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReviewError(f"could not open the folder; it is at {home}") from exc
    return {"folder": str(home)}


def _table(folder: Path, table: str) -> tuple[Path, Path]:
    """(spec path, its list): the list the spec names, or else the one its latest run read."""
    for spec_path in _specs(folder):
        if _spec_name(spec_path) != table or "runs" in spec_path.relative_to(folder).parts:
            continue
        declared = _declared_list(spec_path)
        if declared:
            return spec_path, declared
        runs = _runs_of(spec_path.parent / "runs" / table)
        if not runs:
            break
        run_dir = spec_path.parent / "runs" / table / runs[0]["id"]
        summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
        list_path = _list_path(summary, run_dir)
        if not list_path:
            raise NotFound(f"cannot find the list table {table!r} last ran on")
        return spec_path, list_path
    raise NotFound(f"no table {table!r}")


def _providers(spec_path: Path | None = None) -> dict:
    """Every provider file without problems, for the column editor's menus, with
    whether its key is set where this table runs (never the key itself)."""
    from . import env
    from . import providers as P
    keys = env.load(spec_path) if spec_path else dict(os.environ)
    out = {}
    for name in P.names():
        try:
            provider = P.load(name)
        except (P.ProviderError, OSError):
            continue
        if not P.problems(provider):
            out[name] = {**P.summary(provider), "key_set": bool(str(keys.get(provider["key_env"], "")).strip())}
    return out


def _user_dirs() -> tuple[Path, Path]:
    return env.home() / "providers", env.home() / "senders"


def save_key(body: dict) -> dict:
    """A provider's key, typed into the app, kept in ~/.listmason/.env. Only names a
    provider file asks for (or DeBounce's) can be written, and the value is never sent back."""
    from . import providers as P
    name = str(body.get("name") or "").strip()
    allowed = {"DEBOUNCE_API_KEY"}
    for provider_name in P.names():
        try:
            allowed.add(P.load(provider_name)["key_env"])
        except (P.ProviderError, OSError, KeyError):
            pass
    if name not in allowed:
        raise ReviewError(f"{name or 'that'} is not a key any provider asks for")
    try:
        path = env.save(name, str(body.get("value") or ""))
    except ValueError as exc:
        raise ReviewError(str(exc)) from exc
    return {"saved": name, "where": str(path)}


def _jobs() -> dict:
    from . import providers as P
    return P.JOBS


def spec_payload(folder: Path, table: str) -> dict:
    spec_path, list_path = _table(folder, table)
    raw = spec_edit.columns(spec_path)
    try:
        listed = _listed(spec_path, list_path)
    except tables.TableError:  # a dedupe column not in the list: shown, and `check` says why
        listed = tables.read(list_path)
    if raw:
        spec = load_spec(spec_path)
        spec_hash, max_usd, sample_rows, pricing = spec.hash, spec.max_usd, spec.sample_rows, spec.pricing
    else:  # a new table: the loader wants a column, so read the settings as written
        with spec_path.open("rb") as handle:
            data = tomllib.load(handle)
        spec_hash, pricing = None, shipped_pricing()
        max_usd = float((data.get("budget") or {}).get("max_usd", 1.0))
        sample_rows = int((data.get("sample") or {}).get("rows", 25))
    models = sorted({*shipped_pricing().keys(), *pricing.keys()})
    return {
        "table": table,
        "spec_file": spec_path.relative_to(folder).as_posix(),
        "spec_hash": spec_hash,
        "list": list_path.name,
        "list_rows": len(listed.rows),
        "headers": listed.headers,
        "dedupe": _dedupe_of(spec_path),
        "duplicates": listed.duplicates,
        "max_usd": max_usd,
        "sample_rows": sample_rows,
        "columns": [{"name": c.get("name"), "type": c.get("type"),
                     "config": {k: v for k, v in c.items() if k not in ("name", "type")},
                     # The most one row can use, by the provider's name: what a sample could take.
                     "credits": {credits.name(p): n for p, n in credits.most(c, registry()).items()},
                     "files": spec_edit.file_fields(spec_path, c)} for c in raw],
        "types": {name: module.DOC for name, module in registry().items()},
        "providers": _providers(spec_path),
        "jobs": _jobs(),
        "user_providers_dir": str(_user_dirs()[0]),
        "user_senders_dir": str(_user_dirs()[1]),
        "debounce_key_set": bool(str(env.load(spec_path).get("DEBOUNCE_API_KEY", "")).strip()),
        "models": models,
        "job": table_job(folder, table),
    }


def change_column(folder: Path, table: str, change: dict) -> dict:
    spec_path, list_path = _table(folder, table)
    if _busy(folder, table):
        raise ReviewError("a run of this table is going; wait for it to finish")
    with _LOCK:
        return spec_edit.apply(spec_path, list_path, table, change.get("op", ""), name=change.get("name"),
                               index=change.get("index"), column=change.get("column"), files=change.get("files"))


MAX_PICKED_ROWS = 2000


def start_sample(folder: Path, table: str, body: dict | None = None) -> dict:
    """A sample of the table, or, with ``rows`` and ``refresh`` in the body, the rows a
    person picked with the named columns asked again instead of read from the cache."""
    spec_path, _ = _table(folder, table)
    names = [c["name"] for c in spec_edit.columns(spec_path)]
    if not names:
        raise ReviewError("add a column first: a sample of a table with no columns has nothing to run")
    body = body or {}
    extra: list[str] = []
    if body.get("rows"):
        try:
            rows = sorted({int(n) for n in body["rows"]})
        except (TypeError, ValueError):
            raise ReviewError("rows must be row numbers")
        if len(rows) > MAX_PICKED_ROWS:
            raise ReviewError(f"that is {len(rows):,} rows: pick {MAX_PICKED_ROWS:,} or fewer, or run the table")
        refresh = [str(c) for c in (body.get("refresh") or [])]
        unknown = [c for c in refresh if c not in names]
        if unknown:
            raise ReviewError(f"not a column of this table: {', '.join(unknown)}")
        extra = ["--only-rows", ",".join(map(str, rows))]
        if refresh:
            extra += ["--refresh", ",".join(refresh)]
    return _start_job(folder, table, "sample", extra)


def _start_job(folder: Path, table: str, mode: str, extra: list[str] | None = None) -> dict:
    spec_path, list_path = _table(folder, table)
    going = table_job(folder, table)
    if going and going["state"] == "running":
        return going
    log = spec_path.parent / "runs" / table / f"_app-{mode}.log"
    live = spec_path.parent / "runs" / table / runner.LIVE_FILE
    log.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(PermissionError):  # Windows, while the page is reading it: the run empties it itself
        live.unlink(missing_ok=True)
    handle = log.open("w", encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, "-m", "listmason", mode, str(spec_path.resolve()), "--csv", str(list_path.resolve()), "--json",
         "--live", str(live.resolve()), *(extra or [])],
        cwd=spec_edit.REPO, stdout=handle, stderr=subprocess.STDOUT, text=True)
    _JOBS[table] = {"state": "running", "mode": mode, "started": time.time(), "process": process, "log": log,
                    "handle": handle, "live": live}
    return job_status(table)


def full_plan(folder: Path, table: str) -> dict:
    """What a full run of the table needs, read the way `listmason run` reads it: a
    sample of the spec as it stands, the owner's go when the spec asks for one,
    and a projected cost under the cap."""
    spec_path, list_path = _table(folder, table)
    plan = {"table": table, "list": list_path.name, "rows": None, "max_usd": None, "review_required": False,
            "sample": None, "projected_usd": None, "split": [], "credits": [], "verdict": None, "ready": False, "reason": "",
            "job": job_status(table)}
    if not spec_edit.columns(spec_path):
        plan["reason"] = "This table has no columns yet. Add one and run a sample first."
        return plan
    try:
        spec = load_spec(spec_path)
        listed = _listed(spec_path, list_path)
    except (SpecError, tables.TableError) as exc:
        plan["reason"] = str(exc)
        return plan
    rows = len(listed.rows)
    plan.update(rows=rows, max_usd=spec.max_usd, review_required=spec.review_required)
    sample = runner.find_sample(spec_path.resolve().parent / "runs" / spec.name, spec.hash, listed.sha256)
    if sample is None:
        sampled = any(r.get("mode") == "sample" and not r.get("picked")
                      for r in _runs_of(spec_path.parent / "runs" / spec.name))
        plan["reason"] = ("No sample of the table as it stands: the spec or the list changed since the last one. "
                          "Run a sample first." if sampled else
                          "This table has no sample yet, and the full run's cost is projected from one. Run a sample first.")
        return plan
    run_dir = Path(sample["_dir"])
    types = registry()
    if not credits.counted(sample, spec.columns, types):
        plan["reason"] = ("This sample was made before ListMason counted credits, so it cannot say how many the whole list needs. "
                          "Run a sample again: its remembered answers are free.")
        return plan
    record = {}
    if (run_dir / review.RECORD).is_file():
        record = json.loads((run_dir / review.RECORD).read_text(encoding="utf-8"))
    scale = rows / max(1, int(sample.get("rows_in_list") or rows))
    projected = float(sample.get("projected_full_cost_usd") or 0) * scale
    # Which columns the money goes to, the dearest first. A sample made before this was recorded has no split.
    split = [{"name": c["name"], "usd": round(float(c["projected_full_cost_usd"]) * scale, 4)}
             for c in sample.get("columns") or [] if c.get("projected_full_cost_usd")]
    plan.update(
        sample={"run": run_dir.name, "rows": sample.get("rows_processed"), "cost_usd": sample.get("cost_usd"),
                "started": sample.get("started"), "approved": record.get("approved", 0),
                "rejected": record.get("rejected", 0)},
        projected_usd=round(projected, 4),
        split=sorted(split, key=lambda c: -c["usd"]),
        credits=credits.plan(sample, spec.columns, types, rows, spec.credit_limits),
        verdict=record.get("verdict"),
    )
    if sample.get("failing_columns"):
        plan["reason"] = (f"The sample failed on most rows in {', '.join(sample['failing_columns'])}. "
                          "Fix the cause and sample again.")
        return plan
    plan["ready"] = True
    return plan


def start_full(folder: Path, table: str, body: dict) -> dict:
    """Start the full run on the person's own click: their go and their cap, if
    given, are recorded first. `listmason run` then makes the same checks again."""
    if _busy(folder, table):
        raise ReviewError("a run of this table is going; wait for it to finish")
    plan = full_plan(folder, table)
    if not plan["ready"]:
        raise ReviewError(plan["reason"])
    spec_path, _ = _table(folder, table)
    cap = body.get("max_usd")
    if cap is not None:
        try:
            cap = round(float(cap), 2)
        except (TypeError, ValueError):
            raise ReviewError("the cap must be a number of dollars")
        if cap < plan["projected_usd"]:
            raise ReviewError(f"the cap must be at least the projected ${plan['projected_usd']:.2f}")
    elif plan["projected_usd"] > plan["max_usd"]:
        raise ReviewError(f"the sample projects ${plan['projected_usd']:.2f} for the whole list, above the "
                          f"${plan['max_usd']:.2f} cap. Raise the cap to run it")
    asked = body.get("credits") or {}
    if not isinstance(asked, dict):
        raise ReviewError("credits must be a limit per provider")
    changed = {}
    for one in plan["credits"]:
        try:
            limit = credits.number(asked.get(one["provider"], one["limit"]))
        except (TypeError, ValueError, OverflowError):
            raise ReviewError(f"the {one['name']} limit must be a number of credits")
        if not limit >= one["expected"]:
            raise ReviewError(f"the {one['name']} limit must be at least the {one['expected']:,} credits the sample projects")
        if limit != one["limit"]:
            changed[one["provider"]] = limit
    # Everything was in order, so now the limits are written.
    with _LOCK:
        if cap is not None and cap != plan["max_usd"]:
            spec_edit.set_budget(spec_path, table, cap)
        if changed:
            spec_edit.set_credit_limits(spec_path, table, changed)
    if plan["review_required"] and plan["verdict"] != "go":
        if body.get("go") is not True:
            raise ReviewError("this table's full run waits for your go on the sample")
        record_go(folder, table, plan["sample"]["run"])
    return _start_job(folder, table, "run")


LIVE_ROWS_SHOWN = 500  # a full run shows its first rows filling in; the counts cover every row


def live_state(live: Path, with_rows: bool = True, row_limit: int | None = None) -> dict:
    """The running job as the live file tells it: its rows, and every cell so far.
    Without rows, only the counts; with a row limit, the first rows and every count."""
    state = {"columns": [], "rows": [], "done": False, "cells_done": 0, "cost": 0.0, "column": "", "max_usd": None, "by": "",
             "credits": {}, "credit_limits": {}, "credit_names": {}}
    if not live.is_file():
        return state
    by_row: dict[int, dict] = {}
    for line in live.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue  # a line still being written
        kind = event.get("event")
        if kind == "start":
            state["columns"] = event["columns"]
            state["max_usd"], state["by"] = event.get("max_usd"), event.get("by", "")
            state["credit_limits"], state["credit_names"] = event.get("credit_limits") or {}, event.get("credit_names") or {}
            state["rows"] = [{"row": r["row"], "inputs": r["inputs"], "cells": {}} for r in event["rows"]]
            by_row = {r["row"]: r for r in state["rows"]}
        elif kind == "cell":
            for number in event.get("rows", []):
                if number in by_row:
                    by_row[number]["cells"][event["column"]] = {
                        "value": event.get("value", ""), "fields": event.get("fields") or {}, "status": event.get("status"),
                        "cost": event.get("cost") or 0, "credits": event.get("credits") or {}, "cached": bool(event.get("cached")), "error": event.get("error", "")}
            state["cost"] += float(event.get("cost") or 0)
            credits.add(state["credits"], event.get("credits") or {})
            state["column"] = event["column"]
        elif kind == "column":
            for cell in event.get("cells", []):
                if cell["row"] in by_row:
                    by_row[cell["row"]]["cells"][event["column"]] = {k: v for k, v in cell.items() if k != "row"}
        elif kind == "end":
            state["done"] = True
            state["run"] = event.get("run")
    state["credits"] = credits.tidy(state["credits"])
    state["cells_done"] = sum(len(r["cells"]) for r in state["rows"])
    # Counted over every row, also those a full run does not send.
    state["column_done"] = {c["name"]: sum(c["name"] in r["cells"] for r in state["rows"]) for c in state["columns"]}
    state["total_cells"] = len(state["rows"]) * len(state["columns"])
    state["total_rows"] = len(state["rows"])
    if not with_rows:
        state["rows"] = []
    elif row_limit is not None:
        state["rows"] = state["rows"][:row_limit]
    return state


def job_status(table: str) -> dict | None:
    job = _JOBS.get(table)
    if not job:
        return None
    if job["state"] == "running" and job["process"].poll() is not None:
        job["handle"].close()
        text = job["log"].read_text(encoding="utf-8", errors="replace")
        try:
            payload = json.loads(text[text.index("{"):])
        except ValueError:
            payload = {}
        if payload.get("out_dir"):
            job.update(state="done", run=Path(payload["out_dir"]).name, cost=payload.get("cost_usd"),
                       status=payload.get("status"))
        else:
            job.update(state="failed", problems=payload.get("problems") or [text.strip()[-600:] or "the run stopped"])
        job["finished"] = time.time()
    return {k: v for k, v in job.items() if k not in ("process", "log", "handle", "live")} | {
        "seconds": round((job.get("finished") or time.time()) - job["started"])}


# ---------------------------------------------------------------------------
# Runs an agent started from the command line
# ---------------------------------------------------------------------------

def _live_file(folder: Path, table: str) -> Path:
    for spec_path in _specs(folder):
        if _spec_name(spec_path) == table:
            return spec_path.parent / "runs" / table / runner.LIVE_FILE
    raise NotFound(f"no table called {table}")


def _agent_job(live: Path) -> dict | None:
    """The run in a table's live file, in the shape of a job: every run writes that file,
    so one started from the command line is seen the same way as one started here."""
    if not live.is_file():
        return None
    with live.open("rb") as handle:
        first = handle.readline()
        handle.seek(0, os.SEEK_END)
        handle.seek(max(0, handle.tell() - 4096))
        last = handle.read().rstrip(b"\n").split(b"\n")[-1]
    try:
        start = json.loads(first)
    except ValueError:
        return None
    if start.get("event") != "start" or "started" not in start:
        return None
    job = {"mode": start.get("mode"), "started": start["started"], "by": start.get("by", "agent")}
    if runner.live_held(live):
        return {**job, "state": "running", "seconds": round(time.time() - start["started"])}
    seconds = round(live.stat().st_mtime - start["started"])
    try:
        end = json.loads(last)
    except ValueError:
        end = {}
    if end.get("event") == "end":
        return {**job, "state": "done", "run": end.get("run"), "status": end.get("status"), "seconds": seconds}
    return {**job, "state": "failed", "seconds": seconds,
            "problems": ["the run ended before it finished. The cells it finished are remembered, so running again does not pay for them twice"]}


def table_job(folder: Path, table: str) -> dict | None:
    """The run of this table that is going or was last to finish, whoever started it."""
    own = job_status(table)
    if own and own["state"] == "running":
        return {**own, "by": "app"}
    try:
        other = _agent_job(_live_file(folder, table))
    except NotFound:
        other = None
    if other and (other["state"] == "running" or not own or (other["by"] != "app" and other["started"] > own["started"])):
        return other
    return {**own, "by": "app"} if own else None


def _busy(folder: Path, table: str) -> bool:
    job = table_job(folder, table)
    return bool(job and job["state"] == "running")


def stop_job(folder: Path, table: str) -> dict | None:
    """Ask the run that is going to stop. It finishes the cells in progress, keeps what it
    has as a run of its own, and tells whoever started it that it was stopped."""
    job = table_job(folder, table)
    if not job or job["state"] != "running":
        raise ReviewError("nothing is running on this table")
    _live_file(folder, table).with_name(runner.STOP_FILE).write_text("", encoding="utf-8")
    return {**job, "stopping": True}


def watch(folder: Path) -> dict:
    """What an open page asks every few seconds: which tables are running now, and a stamp
    that changes whenever a table or a run is added, so it knows when to read again."""
    running, marks = [], []
    for spec_path in _specs(folder):
        name = _spec_name(spec_path)
        if not name:
            continue
        runs = spec_path.parent / "runs" / name
        finished = sorted(p.name for p in runs.iterdir() if p.is_dir()) if runs.is_dir() else []
        marks.append(f"{spec_path.relative_to(folder)}:{len(finished)}:{finished[-1] if finished else ''}")
        if runner.live_held(runs / runner.LIVE_FILE):
            running.append(name)
    return {"running": running, "stamp": hashlib.sha256("\n".join(marks).encode("utf-8")).hexdigest()[:16]}


def result_rows(folder: Path, table: str, run: str, filled: str | None = None, skip_rejected: bool = True,
                where: dict[str, list[str]] | None = None, skip=None) -> tuple[list[str], list[dict]]:
    """A run's rows as the review left them: the reviewer's own text in place of the
    run's, a rejected row's signed-off text blank (or the row left out), only rows
    where ``filled`` has a value and each ``where`` column holds one of its values
    (ignoring case). ``skip``, given a row that passed all that and its values, may still
    leave it out. Returns (every column, rows)."""
    if not run:
        raise ReviewError("this table has not run yet, so there are no results")
    payload = run_payload(folder, table, run)
    headers = [*payload["inputs"], *payload["outputs"]]
    if filled and filled not in headers:
        raise ReviewError(f"no column {filled!r} in this run")
    where = {k: {str(v).strip().lower() for v in vs} for k, vs in (where or {}).items()}
    unknown = [k for k in where if k not in headers]
    if unknown:
        raise ReviewError(f"no such column(s) in this run: {', '.join(unknown)}")
    column = payload["edit_column"]
    rows = []
    for row in payload["rows"]:
        values = dict(row["inputs"])  # the output row: the list plus what the run added
        if column:
            if row["edited"] is not None:
                values[column] = row["edited"]
            if row["decision"] == "reject":
                if skip_rejected:
                    continue
                if row["edited"] is None:
                    values[column] = ""
        if filled and not str(values.get(filled, "")).strip():
            continue
        if any(str(values.get(k, "")).strip().lower() not in allowed for k, allowed in where.items()):
            continue
        if skip and skip(row, values):
            continue
        rows.append(values)
    return headers, rows


def export_csv(folder: Path, table: str, run: str, columns: list[str] | None = None,
               filled: str | None = None, skip_rejected: bool = True,
               where: dict[str, list[str]] | None = None) -> tuple[str, str, int]:
    """A run's results as CSV text, as the review left them, with only the columns
    asked for. Returns (file name, text, rows)."""
    if not run:
        raise ReviewError("this table has not run yet, so there are no results to download")
    headers, rows = result_rows(folder, table, run, filled, skip_rejected, where)
    chosen = [c for c in (columns or headers) if c]
    unknown = [c for c in chosen if c not in headers]
    if unknown:
        raise ReviewError(f"no such column(s) in this run: {', '.join(unknown)}")
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(chosen)
    for values in rows:
        writer.writerow([values.get(c, "") for c in chosen])
    return f"{table}-{run}.csv", out.getvalue(), len(rows)  # the run's folder name says sample or run


# ---------------------------------------------------------------------------
# Sending a run's rows to a sending platform: an Apollo sequence or an Instantly campaign
# ---------------------------------------------------------------------------

SEND_PROFILES = "_send.toml"  # in the opened folder: each account a table may send to, and its key's name


def _platforms() -> dict:
    """The sending tools, as plug-ins (listmason/senders/ and ~/.listmason/senders/), in the order shown."""
    from . import senders
    return senders.registry()


def _platform(name: str):
    from . import senders
    return senders.load(name)


def _send_profiles(folder: Path) -> dict[str, dict]:
    """The accounts tables may send to, kept beside the tables and out of the code: one
    table per account under the tool's name, e.g. [apollo.NAME] with name, mailbox, and
    key = "{{env.KEY}}" (a master API key), or [instantly.NAME] with name, workspace, and
    key. A plug-in's ACCOUNT_KEYS says what its accounts name. Ids are "TOOL.NAME"."""
    path = folder / SEND_PROFILES
    if not path.is_file():
        return {}
    with path.open("rb") as handle:
        found = tomllib.load(handle)
    return {f"{platform}.{k}": {**v, "platform": platform}
            for platform in _platforms() for k, v in (found.get(platform) or {}).items() if isinstance(v, dict)}


def _resolve_profile(profiles: dict[str, dict], to: str, platform: str = "") -> tuple[str, str]:
    """A profile id from what a person or a spec wrote: "apollo.acme", or just "acme".
    Returns (id, problem)."""
    to = str(to or "").strip()
    if to in profiles:
        return to, ""
    named = [k for k in profiles if k.split(".", 1)[1] == to and (not platform or k.startswith(platform + "."))]
    if len(named) == 1:
        return named[0], ""
    if len(named) > 1:
        return "", f"more than one account is called {to}: say {' or '.join(named)}"
    choices = ", ".join(profiles) or f"none set up yet, in {SEND_PROFILES}"
    return "", f"choose where to send: {choices}"


def _env_value(template: str, spec_path: Path) -> str:
    from . import env
    match = re.fullmatch(r"\{\{\s*env\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}", str(template or "").strip())
    return env.load(spec_path).get(match.group(1), "") if match else ""


def _send_settings(folder: Path, table: str, body: dict) -> dict:
    """What a send uses: the table's [send.apollo] or [send.instantly], with the request's
    choices on top, and the latest full run unless a run is named."""
    spec_path, _ = _table(folder, table)
    with spec_path.open("rb") as handle:
        sections = tomllib.load(handle).get("send") or {}
    profiles = _send_profiles(folder)
    tools = list(_platforms())
    asked = str(body.get("to") or "")
    platform = asked.split(".", 1)[0] if asked.split(".", 1)[0] in tools and "." in asked else ""
    if not platform and asked:
        resolved, _ = _resolve_profile(profiles, asked)
        platform = resolved.split(".", 1)[0] if resolved else ""
    platform = platform or next((p for p in tools if sections.get(p)), tools[0])
    written = sections.get(platform) or {}
    settings = {"to": written.get("to", ""), "campaign": written.get("campaign") or written.get("sequence", ""),
                "variables": list(written.get("variables") or []), "map": dict(written.get("map") or {}),
                "where": dict(written.get("where") or {}), "skip_if_in_workspace": written.get("skip_if_in_workspace", True)}
    for name in settings:
        if body.get(name) not in (None, ""):
            settings[name] = body[name]
    settings["platform"] = platform
    runs = [r for r in workspace(folder)["tables"] if r["name"] == table][0]["runs"]
    run = body.get("run") or next((r["id"] for r in runs if r.get("mode") == "run"), "")
    if not run:
        raise ReviewError("this table has no full run yet; send a run of all rows")
    settings["run"] = run
    payload = run_payload(folder, table, run)
    # A list with no email column of its own: the address is the one a waterfall found.
    found = next((s for s in reversed(payload["steps"]) if s.get("type") == "waterfall"
                  and "email" in str(s["config"].get("job", ""))), None)
    if found and "email" not in settings["map"] and not any(h.lower() == "email" for h in payload["inputs"] + payload["outputs"]):
        settings["map"] = {**settings["map"], "email": found["name"]}
    if not settings["where"]:
        # An email check in the run: only the addresses it called safe, unless told otherwise.
        # A waterfall that checks its finds keeps a risky one as a fallback, so it is held to the same rule.
        check = next((s["name"] for s in payload["steps"] if s.get("type") == "verify"), None)
        own = f"{found['name']}_check" if found and found["config"].get("verify") else ""
        if check:
            settings["where"] = {check: ["safe"]}
        elif own and settings["map"].get("email") == found["name"] and own in payload["outputs"]:
            settings["where"] = {own: ["safe"]}
    return settings


def _records(platform: str, rows: list[dict], settings: dict) -> list[dict]:
    module = _platform(platform)
    return [module.record(r, settings["map"], settings["variables"]) for r in rows]


def _sendable(folder: Path, table: str, settings: dict) -> tuple[list[str], list[dict], int]:
    """The rows a send may take, and how many were held back because their text was blanked:
    by a check that caught a bad line, or by somebody's rejection in an earlier run. Sent as
    they are, they would go out with the line missing, or with the draft that was turned down.
    Writing the text yourself lets a row go. So does approving it, unless what would be sent
    is the blank itself."""
    used = {*settings["variables"], *settings["map"].values()}
    held = 0

    def skip(row: dict, values: dict) -> bool:
        nonlocal held
        blanked = [name for name, cell in row["cells"].items() if cell["status"] == "empty"
                   and (cell["reviewed"] or cell["fields"].get("flags")) and not str(values.get(name, "")).strip()]
        hold = bool(blanked) and (row["decision"] != "approve" or any(name in used for name in blanked))
        held += hold
        return hold

    headers, rows = result_rows(folder, table, settings["run"], where=settings["where"], skip=skip)
    return headers, rows, held


def _id_field(platform: str) -> str:
    return getattr(_platform(platform), "ID_FIELD", "email")


def send_plan(folder: Path, table: str, body: dict | None = None) -> dict:
    """What a send would do, read back from the sending platform and touching nothing."""
    body = body or {}
    spec_path, _ = _table(folder, table)
    profiles = _send_profiles(folder)
    settings = _send_settings(folder, table, body)
    platform = settings["platform"]
    headers, rows, blanked = _sendable(folder, table, settings)
    records = _records(platform, rows, settings)
    from . import senders
    module = _platform(platform)
    id_field = _id_field(platform)
    without_email = sum(1 for x in records if not x.get(id_field))
    tools = _platforms()
    plan = {"table": table, **settings, "platform_name": module.LABEL, "tool": senders.info(module),
            "profiles": {k: f"{tools[v['platform']].LABEL}: {v.get('name', k.split('.', 1)[1])}"
                         for k, v in profiles.items()},
            "columns": headers, "rows": len(records) - without_email, "without_email": without_email, "blanked": blanked,
            "preview": records[:3], "target": None, "problem": "", "sent_before": _sent_log(folder, table, settings["run"])}
    if not settings["to"]:
        plan["problem"] = _resolve_profile(profiles, "")[1]
        return plan
    to, problem = _resolve_profile(profiles, settings["to"], platform)
    if problem:
        plan["problem"] = problem
        return plan
    plan["to"] = to
    profile = profiles[to]
    if not settings["campaign"]:
        word = getattr(module, "CAMPAIGN", "campaign")
        hint = getattr(module, "CAMPAIGN_HINT", "")
        plan["problem"] = f"give the {word}'s id" + (f" ({hint})" if hint else "")
        return plan
    key = _env_value(profile.get("key", ""), spec_path)
    try:
        plan["target"] = module.check(key, profile, str(settings["campaign"]), list(settings["variables"]))
    except senders.errors(module) as exc:
        plan["problem"] = str(exc)
    return plan


def _sent_log(folder: Path, table: str, run: str) -> list[dict]:
    _, run_dir = _find_run(folder, table, run)
    path = run_dir / "sent.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def send_rows(folder: Path, table: str, body: dict) -> dict:
    """Add the run's rows to the sequence or campaign, after the same checks as the plan. Only
    on the owner's word: their click in the app, or their words given to `listmason send`."""
    if body.get("confirm") is not True:
        raise ReviewError("sending needs the owner's word")
    plan = send_plan(folder, table, body)
    if plan["problem"] or not plan["target"]:
        raise ReviewError(plan["problem"] or "the sequence or campaign could not be checked")
    if not plan["rows"]:
        raise ReviewError("no rows to send")
    from . import senders
    spec_path, _ = _table(folder, table)
    platform = plan["platform"]
    module = _platform(platform)
    profile = _send_profiles(folder)[plan["to"]]
    key = _env_value(profile.get("key", ""), spec_path)
    _, rows, _ = _sendable(folder, table, plan)
    id_field = _id_field(platform)
    records = [x for x in _records(platform, rows, plan) if x.get(id_field)]
    try:
        counts = module.send(records, key, str(plan["campaign"]), plan["target"],
                             {"skip_if_in_workspace": bool(plan["skip_if_in_workspace"])})
    except senders.errors(module) as exc:
        raise ReviewError(str(exc)) from exc
    ids = counts.pop("ids", [])
    summary = str(counts.pop("summary", "") or f"{counts.get('added', 0)} added")
    target = {k: v for k, v in plan["target"].items() if k in ("workspace", "campaign")}
    entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "to": platform, **target,
             "variables": plan["variables"], "map": plan["map"], "where": plan["where"],
             "by": str(body.get("reviewer") or getpass.getuser()), "words": str(body.get("words") or ""),
             **counts, "summary": summary, "added": int(counts.get("added", 0)), "ids": ids}
    _, run_dir = _find_run(folder, table, plan["run"])
    with _LOCK:
        log = _sent_log(folder, table, plan["run"])
        log.append(entry)
        (run_dir / "sent.json").write_text(json.dumps(log, indent=1, ensure_ascii=False), encoding="utf-8")
    return {k: v for k, v in entry.items() if k not in ("ids", "lead_ids", "contact_ids")}


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def _column_list(text: str) -> list[str] | None:
    """Columns asked for in a download: a JSON list (headers may hold commas), or comma-separated."""
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return [c for c in text.split(",") if c] or None
    return [str(c) for c in value] if isinstance(value, list) and value else None


def _handler(folder: Path):
    class Handler(BaseHTTPRequestHandler):
        server_version = "listmason"

        def log_message(self, fmt, *args):  # quiet: the terminal is for the person
            pass

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, status: int = 200) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json")

        def _query(self) -> dict:
            return {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}

        def do_GET(self):
            path = urlsplit(self.path).path
            try:
                if path == "/api/workspace":
                    return self._json(workspace(folder))
                if path == "/api/run":
                    q = self._query()
                    return self._json(run_payload(folder, q.get("table", ""), q.get("run", "")))
                if path == "/api/spec":
                    return self._json(spec_payload(folder, self._query().get("table", "")))
                if path == "/api/job":
                    return self._json({"job": table_job(folder, self._query().get("table", ""))})
                if path == "/api/updates":
                    return self._json(updates.state())
                if path == "/api/watch":
                    return self._json(watch(folder))
                if path == "/api/live":
                    name = self._query().get("table", "")
                    job = table_job(folder, name)
                    if not job:
                        return self._json({"columns": [], "rows": [], "done": False})
                    return self._json(live_state(_live_file(folder, name), row_limit=LIVE_ROWS_SHOWN if job.get("mode") == "run" else None))
                if path == "/api/full":
                    return self._json(full_plan(folder, self._query().get("table", "")))
                if path == "/api/download":
                    q = self._query()
                    name, text, _ = export_csv(
                        folder, q.get("table", ""), q.get("run", ""),
                        columns=_column_list(q.get("columns", "")),
                        filled=q.get("filled") or None, skip_rejected=q.get("rejected", "skip") == "skip")
                    body = text.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                return self._static(path)
            except NotFound as exc:
                return self._json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
            except (ReviewError, tables.TableError) as exc:
                return self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:  # the page shows it; the server keeps running
                return self._json({"error": f"{type(exc).__name__}: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_POST(self):
            path = urlsplit(self.path).path
            # Only this page may write: a page on another site cannot set this header
            # without a preflight the server never answers.
            if self.headers.get("X-ListMason") != "1":
                return self._json({"error": "missing X-ListMason header"}, HTTPStatus.FORBIDDEN)
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if path == "/api/review":
                    q = self._query()
                    return self._json(save_review(folder, q.get("table", ""), q.get("run", ""), body))
                if path == "/api/column":
                    return self._json(change_column(folder, self._query().get("table", ""), body))
                if path == "/api/key":
                    return self._json(save_key(body))
                if path == "/api/updates":
                    return self._json(updates.switch(body.get("on") is True))
                if path == "/api/welcomed":
                    return self._json(updates.welcomed())
                if path == "/api/sample":
                    return self._json({"job": start_sample(folder, self._query().get("table", ""), body)})
                if path == "/api/stop":
                    return self._json({"job": stop_job(folder, self._query().get("table", ""))})
                if path == "/api/full":
                    return self._json({"job": start_full(folder, self._query().get("table", ""), body)})
                if path == "/api/table":
                    return self._json(create_table(folder, str(body.get("name") or ""), str(body.get("file_name") or ""),
                                                   body.get("csv"), str(body.get("folder") or "")))
                if path == "/api/folder":
                    return self._json(create_folder(folder, str(body.get("name") or "")))
                if path == "/api/send/plan":
                    return self._json(send_plan(folder, self._query().get("table", ""), body))
                if path == "/api/send":
                    return self._json(send_rows(folder, self._query().get("table", ""), body))
                if path == "/api/dedupe":
                    return self._json(set_dedupe(folder, self._query().get("table", ""), body.get("columns") or []))
                if path == "/api/reveal":
                    return self._json(reveal_table(folder, self._query().get("table", "")))
                if path == "/api/move":
                    return self._json(move_table(folder, str(body.get("table") or ""), str(body.get("folder") or "")))
                return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            except NotFound as exc:
                return self._json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
            except spec_edit.EditError as exc:
                return self._json({"error": "; ".join(exc.problems), "problems": exc.problems}, HTTPStatus.BAD_REQUEST)
            except ReviewError as exc:
                return self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                return self._json({"error": f"{type(exc).__name__}: {exc}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def _static(self, path: str):
            if not DIST.is_dir():
                return self._send(500, b"The app is not built. Run `npm run build` in listmason/app.", "text/plain")
            target = (DIST / path.lstrip("/")).resolve()
            if path in ("", "/") or not target.is_file() or DIST.resolve() not in target.parents:
                target = DIST / "index.html"
            self._send(200, target.read_bytes(), _TYPES.get(target.suffix, "application/octet-stream"))

    return Handler


class _Server(ThreadingHTTPServer):
    # On Windows this setting lets two servers share one port, and either may answer.
    allow_reuse_address = os.name != "nt"


def serve(folder: Path, port: int = 0, open_browser: bool = True) -> None:
    folder = folder.resolve()
    # The same address each time when it is free: the browser remembers pinned and
    # hidden columns per address, so a new port would forget them.
    httpd = None
    for candidate in ([port] if port else [8765, 8766, 8767, 8768, 0]):
        try:
            httpd = _Server(("127.0.0.1", candidate), _handler(folder))
            break
        except OSError:
            continue
    if httpd is None:
        raise OSError(f"port {port} is in use")
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"ListMason is open at {url}\n  folder: {folder}\n  Press Ctrl+C to stop.", flush=True)
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
