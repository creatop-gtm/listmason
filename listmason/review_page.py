"""A review page: one self-contained HTML file for reading a run and deciding on it.

A spreadsheet is the wrong place to read a 17,000-character prompt or a
300-word research note. This writes a single file that opens in any browser,
with nothing to install and nothing sent anywhere:

    Rows      one prospect at a time, every step in the order it ran, with the
              reviewer's decision, edits, and note at the bottom
    Prompts   every step's prompt and settings, word for word, set for reading

Decisions are kept in the browser as the reviewer works and saved with one
button as a file that ``listmason review apply`` reads.
"""

from __future__ import annotations

import csv
import json
import tomllib
from pathlib import Path

from .columns.base import RESERVED_KEYS
from .review import DECISION, NOTE, ROW, ReviewError
from .template import render

PAGE = "review.html"
# Config values longer than this are shown as text to read, not as a setting.
LONG = 160

_WHAT = {
    "fetch": "Reads a web page and keeps its main text. No model.",
    "ai": "Sends one prompt to a model. The prompt is the same for every row; only the parts in double braces change.",
    "http": "Calls an API and takes values out of the answer. No model.",
    "verify": "Checks whether an email address is safe to send to. No model.",
    "check": "Applies fixed rules to text another step wrote. No model. A row that fails is left blank, with the reason.",
}


def _columns(run_dir: Path) -> list[dict]:
    """The spec's columns as they ran, with included files in place."""
    resolved = run_dir / "spec.resolved.json"
    if resolved.is_file():
        return json.loads(resolved.read_text(encoding="utf-8"))["columns"]
    with (run_dir / "spec.toml").open("rb") as handle:
        return tomllib.load(handle).get("column", [])


def _plain(value):
    """Config text as a person would read it: escaped braces back to plain
    ones, templates left exactly as written."""
    return render(value, lambda ref: None)


def build(run_dir: Path, show: list[str] | None = None, edit: list[str] | None = None,
          labels: dict[str, str] | None = None) -> Path:
    try:
        summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
        with (run_dir / "output.csv").open(newline="", encoding="utf-8") as handle:
            output = list(csv.DictReader(handle))
        # Split on newlines only. str.splitlines() also breaks on characters such
        # as U+2028, which a model can write into a cell.
        cells = [json.loads(line) for line in (run_dir / "cells.jsonl").read_text(encoding="utf-8").split("\n")
                 if line.strip()]
        columns = _columns(run_dir)
    except (OSError, ValueError, KeyError) as exc:
        raise ReviewError(f"not a run folder: {run_dir} ({exc})") from exc

    labels = labels or {}
    show = show or []
    produced = summary.get("new_columns", [])
    inputs = [h for h in (output[0].keys() if output else []) if h not in produced]
    missing = [c for c in show if c not in inputs]
    if missing:
        raise ReviewError(f"--show names column(s) not in the list: {', '.join(missing)}. Available: {', '.join(inputs)}")
    # By default the reviewer edits the last column the run kept: the finished text.
    names = [c["name"] for c in columns]
    kept = [n for n in names if n in produced]
    edit = edit or (kept[-1:] if kept else [])
    bad = [c for c in edit if c not in produced]
    if bad:
        raise ReviewError(f"--edit names column(s) the run did not produce: {', '.join(bad)}. Produced: {', '.join(produced)}")

    stats = {c["name"]: c for c in summary.get("columns", [])}
    steps = []
    for number, column in enumerate(columns, start=1):
        config = {k: _plain(v) for k, v in column.items() if k not in RESERVED_KEYS}
        texts, settings = [], []
        for key, value in config.items():
            if isinstance(value, str) and (len(value) > LONG or "\n" in value):
                texts.append({"title": key, "text": value})
            elif isinstance(value, (dict, list)):
                settings.append({"key": key, "value": json.dumps(value, ensure_ascii=False)})
            else:
                settings.append({"key": key, "value": value if isinstance(value, str) else json.dumps(value)})
        for key in ("skip_if_empty", "skip_if_filled", "only_if"):
            if column.get(key):
                settings.append({"key": key, "value": json.dumps(column[key], ensure_ascii=False)})
        steps.append({
            "number": number,
            "name": column["name"],
            "label": labels.get(column["name"], column["name"]),
            "type": column.get("type", ""),
            "what": _WHAT.get(column.get("type", ""), ""),
            "kept": column.get("keep", True) is not False,
            "texts": texts,
            "settings": settings,
            "stats": {k: stats.get(column["name"], {}).get(k) for k in
                      ("ok", "empty", "skipped", "error", "truncated", "reviewed", "cost_usd", "credits", "flags")},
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
            "truncated": bool(meta.get("truncated")),
            "reviewed": bool(meta.get("reviewed")),
        }
    order.sort()
    if len(order) != len(output):
        raise ReviewError(f"{run_dir} is inconsistent: {len(output)} output rows, {len(order)} logged rows")
    rows = [{"row": number, "context": {c: source.get(c, "") for c in show}, "cells": by_row[number]}
            for number, source in zip(order, output)]

    data = {
        "id": f"{summary.get('spec')}:{summary.get('spec_hash')}:{run_dir.name}",
        "spec": summary.get("spec"),
        "mode": summary.get("mode"),
        "run": run_dir.name,
        "run_dir": str(run_dir),
        "cost_usd": summary.get("cost_usd"),
        "credits": summary.get("credits") or {},
        "credit_names": summary.get("credit_names") or {},
        "rows_in_list": summary.get("rows_in_list"),
        "show": [{"name": c, "label": labels.get(c, c)} for c in show],
        "edit": edit,
        "steps": steps,
        "rows": rows,
        "headers": {"row": ROW, "decision": DECISION, "note": NOTE},
    }
    # Run text goes inside a script block, so no "<" may survive in it: "</script"
    # would end the block, and "<!--<script" changes how the rest is parsed. As
    # \u003c it is the same character to JSON and nothing at all to HTML. The
    # two line separators break string literals in some browsers.
    blob = (json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))
    template = Path(__file__).with_name("review_page.html").read_text(encoding="utf-8")
    path = run_dir / PAGE
    path.write_text(template.replace("/*LISTMASON_DATA*/null", blob), encoding="utf-8")
    return path
