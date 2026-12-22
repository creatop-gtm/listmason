"""The ``written`` column type: cells written by a person or an agent, not computed.

Some work is done outside a run: an agent in a conversation writes openers for
the best accounts, a person edits a list by hand. This column shows that work in
the table like any other column, so it can be read, reviewed, and downloaded
with the rest. The cells live in a file beside the spec, one JSON line per row:

    {"key": "ana@acme.com", "value": "the opener", "by": "subagent (Opus 5.5)"}

and ``listmason cells write`` merges new lines into it. A row with no line yet is
empty, marked "not written yet". Nothing is called and nothing is spent; the
cells are never cached, so an edit to the file shows on the next run.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from .base import RESERVED_KEYS, Context, Result

TYPE = "written"
DEFAULT_WORKERS = 8
CACHE = False

DOC = """
from      (required) the file of written cells, beside the spec, e.g. "written/opener.jsonl":
          one JSON object a line, {"key": ..., "value": ..., "by": ...}, optionally "fields": {...}
match     (required) the row's key, as in the file, e.g. "{{email}}". Compared without case or spaces
fields    optional list of field names a line may carry in "fields", written as <column>_<field>
outputs   value = the written text; the cell's source says who wrote it. Free, no call.
""".strip()

KNOWN_KEYS = {"from", "match", "fields"}

_files: dict[Path, tuple[float, dict]] = {}
_lock = threading.Lock()


def validate(cfg: dict, ctx: Context) -> list[str]:
    problems = []
    if not isinstance(cfg.get("from"), str) or not cfg["from"].strip():
        problems.append('from is required, e.g. from = "written/opener.jsonl"')
    elif Path(cfg["from"]).is_absolute() or ".." in Path(cfg["from"]).parts:
        problems.append("from must be a path beside the spec, without ..")
    if not isinstance(cfg.get("match"), str) or not cfg["match"].strip():
        problems.append('match is required, e.g. match = "{{email}}"')
    for key in sorted(set(cfg) - KNOWN_KEYS - RESERVED_KEYS):
        problems.append(f"unknown key {key!r} for a written column")
    return problems


def estimate(cfg: dict, n_rows: int, ctx: Context) -> float:
    return 0.0


def norm(key: str) -> str:
    return " ".join(str(key or "").split()).casefold()


def read(path: Path) -> dict[str, dict]:
    """key -> its latest line. Later lines win, so a rewrite only needs appending."""
    entries: dict[str, dict] = {}
    if not path.is_file():
        return entries
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("key"):
            entries[norm(entry["key"])] = entry
    return entries


def _entries(path: Path) -> dict[str, dict]:
    """The file, read once per change rather than once per row."""
    stamp = path.stat().st_mtime if path.is_file() else -1.0
    with _lock:
        cached = _files.get(path)
        if cached is None or cached[0] != stamp:
            cached = (stamp, read(path))
            _files[path] = cached
        return cached[1]


def run(cfg: dict, ctx: Context) -> Result:
    try:
        base = ctx.base or Path.cwd()
        entry = _entries((base / str(cfg.get("from") or "")).resolve()).get(norm(cfg.get("match", "")))
        if entry is None:
            return Result.skipped("not written yet", source="written")
        fields = entry.get("fields") if isinstance(entry.get("fields"), dict) else {}
        wanted = cfg.get("fields") or []
        return Result.ok(str(entry.get("value") or ""), fields={f: str(fields.get(f, "")) for f in wanted},
                         source=str(entry.get("by") or "written"),
                         meta={k: entry[k] for k in ("by", "at", "note") if k in entry})
    except Exception as exc:  # run() must never raise
        return Result.fail(f"written failed: {type(exc).__name__}: {exc}", retryable=False)
