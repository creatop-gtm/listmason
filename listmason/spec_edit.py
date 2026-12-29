"""Editing a spec's columns from the table app, one column at a time.

A spec is a TOML file a person or an agent wrote, often with comments that
explain a choice. So the file is never rewritten whole: it is split into its
``[[column]]`` blocks, only the block being changed is written again, and
everything else stays exactly as it was. (Comments inside the changed block
are lost; comments anywhere else are kept.)

Every change is checked with ``listmason check`` against the table's list before
it is kept. If the check finds problems the file goes back to how it was and
the problems are returned. The version before each change is copied into
``runs/<spec>/_spec-history/``, so nothing an edit replaces is lost.

A setting whose whole value is one ``{{file:...}}`` include is edited in that
file, not in the spec: that is where the person keeps long prompts.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

_COLUMN = re.compile(r"^\s*\[\[\s*column\s*\]\]\s*(#.*)?$")
_TABLE = re.compile(r"^\s*\[(?!\[)\s*([^\]]+?)\s*\]\s*(#.*)?$")
_ONLY_FILE = re.compile(r"^\{\{\s*file:\s*([^}]+?)\s*\}\}$")
_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")
REPO = Path(__file__).resolve().parent.parent


class EditError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def split(text: str) -> tuple[str, list[str], str]:
    """(everything before the first column, each column block, everything after)."""
    head: list[str] = []
    blocks: list[list[str]] = []
    tail: list[str] = []
    state = "head"
    for line in text.splitlines(keepends=True):
        if _COLUMN.match(line):
            blocks.append([line])
            state = "column"
            continue
        table = _TABLE.match(line)
        if state == "column" and table and not table.group(1).startswith("column."):
            state = "tail"
        (head if state == "head" else blocks[-1] if state == "column" else tail).append(line)
    return "".join(head), ["".join(b) for b in blocks], "".join(tail)


def columns(path: Path) -> list[dict]:
    """Each column as written: values raw, includes not expanded."""
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    found = data.get("column", [])
    return found if isinstance(found, list) else []


def file_fields(path: Path, column: dict) -> dict[str, dict]:
    """Settings whose whole value is one file include: key -> {path, text}."""
    out = {}
    for key, value in column.items():
        match = _ONLY_FILE.match(value.strip()) if isinstance(value, str) else None
        if not match:
            continue
        target = _safe_file(path, match.group(1))
        out[key] = {"path": match.group(1), "text": target.read_text(encoding="utf-8") if target.is_file() else ""}
    return out


def _safe_file(spec_path: Path, relative: str) -> Path:
    base = spec_path.resolve().parent
    target = (base / relative).resolve()
    if base != target and base not in target.parents:
        raise EditError([f"{relative} is outside the spec's folder"])
    return target


# ---------------------------------------------------------------------------
# Writing TOML for one column
# ---------------------------------------------------------------------------

def _key(key: str) -> str:
    return key if _BARE_KEY.match(key) else json.dumps(key, ensure_ascii=False)


def _string(value: str) -> str:
    # TOML basic strings take JSON's escapes, so json.dumps is a safe fallback.
    if "\n" in value:
        if len(value) < 80:
            return json.dumps(value, ensure_ascii=False)  # a short two-line prompt reads better on one line
        if "'''" not in value and not value.endswith("'"):
            return "'''\n" + value + "'''"
        return json.dumps(value, ensure_ascii=False)
    plain = not any(ord(c) < 32 for c in value)
    if plain and "\\" not in value and '"' not in value:
        return '"' + value + '"'
    if plain and "'" not in value:
        return "'" + value + "'"  # literal: backslashes in a pattern stay as written
    return json.dumps(value, ensure_ascii=False)


def _value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, list):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_key(str(k))} = {_value(v)}" for k, v in value.items()) + " }"
    raise EditError([f"cannot write a value of type {type(value).__name__}"])


def dump(column: dict) -> str:
    lines = ["[[column]]"]
    ordered = ["name", "type"] + [k for k in column if k not in ("name", "type")]
    for key in ordered:
        if key in column and column[key] is not None:
            lines.append(f"{_key(key)} = {_value(column[key])}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Changes
# ---------------------------------------------------------------------------

def _check(spec_path: Path, list_path: Path) -> list[str]:
    result = subprocess.run(
        [sys.executable, "-m", "listmason", "check", str(spec_path), "--csv", str(list_path), "--json"],
        cwd=REPO, capture_output=True, text=True, encoding="utf-8", timeout=120)
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        return [result.stderr.strip() or "the check gave no answer"]
    return [] if payload.get("ok") else list(payload.get("problems") or ["the check failed"])


def _history(spec_path: Path, name: str) -> None:
    folder = spec_path.resolve().parent / "runs" / name / "_spec-history"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    shutil.copyfile(spec_path, folder / f"{stamp}-{spec_path.name}")


def _renamed(spec_path: Path, current: list[dict], blocks: list[str], old: str, new: str) -> tuple[list[str], dict]:
    """The blocks with one column renamed, and every later reference to it (in
    templates, skip_if_empty, only_if, and included prompt files) changed with it.
    Its fields move too: research_sells becomes notes_sells. Returns (blocks, files)."""
    from .columns import registry
    from .spec import output_names
    from .template import _PATTERN, normalise
    i = [c.get("name") for c in current].index(old)
    module = registry().get(current[i].get("type"))
    mapping = {normalise(o): new + o[len(old):] for o in output_names(current[i], module)}

    def ref(name: str) -> str:
        return mapping.get(normalise(name), name)

    def fix_text(text: str) -> str:
        def one(match):
            if match.group(1) is not None:
                return match.group(0)
            return "{{" + "|".join(ref(part.strip()) for part in match.group(2).split("|")) + "}}"
        return _PATTERN.sub(one, text)

    def fix(key, value):
        if key in ("skip_if_empty", "skip_if_filled") and isinstance(value, list):
            return [ref(v) if isinstance(v, str) else v for v in value]
        if key == "only_if" and isinstance(value, dict):
            return {ref(k): v for k, v in value.items()}
        if isinstance(value, str):
            return fix_text(value)
        if isinstance(value, list):
            return [fix(None, v) for v in value]
        if isinstance(value, dict):
            return {k: fix(None, v) for k, v in value.items()}
        return value

    files: dict[str, str] = {}
    out = list(blocks)
    out[i] = dump({**current[i], "name": new}) + ("\n" if blocks[i].endswith("\n\n") else "")
    for j in range(i + 1, len(current)):
        included = file_fields(spec_path, current[j])
        changed = {k: (v if k in included else fix(k, v)) for k, v in current[j].items()}
        for key, info in included.items():
            text = fix_text(info["text"])
            if text != info["text"]:
                files[info["path"]] = text
        if changed != current[j]:
            out[j] = dump(changed) + ("\n" if blocks[j].endswith("\n\n") else "")
    return out, files


def apply(spec_path: Path, list_path: Path, spec_name: str, op: str, name: str | None = None,
          index: int | None = None, column: dict | None = None, files: dict | None = None) -> dict:
    """Change one column, check the result, and keep it only if the check passes."""
    text = spec_path.read_text(encoding="utf-8")
    head, blocks, tail = split(text)
    current = columns(spec_path)
    if len(current) != len(blocks):
        raise EditError(["the spec's columns could not be told apart; edit this file by hand"])
    names = [c.get("name") for c in current]

    if op in ("update", "delete", "rename") and name not in names:
        raise EditError([f"no column named {name!r}"])
    if op in ("update", "insert") and not isinstance(column, dict):
        raise EditError(["the column's settings are missing"])
    if op == "insert":
        new_name = str(column.get("name") or "").strip()
        if not re.match(r"^[a-z][a-z0-9_]*$", new_name):
            raise EditError(["a column name is lowercase letters, digits, and underscores, starting with a letter"])
        if new_name in names:
            raise EditError([f"there is already a column named {new_name!r}"])
        if not column.get("type"):
            raise EditError(["choose what the column does"])
    if op == "update" and column.get("name") not in (None, name):
        raise EditError(["to rename a column, use rename: it changes the columns that read it too"])
    if op == "rename":
        new_name = str((column or {}).get("name") or "").strip()
        if not re.match(r"^[a-z][a-z0-9_]*$", new_name):
            raise EditError(["a column name is lowercase letters, digits, and underscores, starting with a letter"])
        if new_name in names:
            raise EditError([f"there is already a column named {new_name!r}"])
        blocks, files = _renamed(spec_path, current, blocks, name, new_name)

    if op == "rename":
        pass
    elif op == "update":
        i = names.index(name)
        blocks[i] = dump({**column, "name": name}) + ("\n" if blocks[i].endswith("\n\n") else "")
    elif op == "delete":
        blocks.pop(names.index(name))
    elif op == "insert":
        at = len(blocks) if index is None else max(0, min(int(index), len(blocks)))
        blocks.insert(at, dump(column) + "\n")
    else:
        raise EditError([f"unknown change {op!r}"])

    # Separate blocks by a blank line, as a person would.
    body = "".join(b if b.endswith("\n\n") else b.rstrip("\n") + "\n\n" for b in blocks)
    new_text = head + body.rstrip("\n") + "\n" + (("\n" + tail.lstrip("\n")) if tail.strip() else "")

    touched: dict[Path, str | None] = {}
    for relative, file_text in (files or {}).items():
        target = _safe_file(spec_path, relative)
        touched[target] = target.read_text(encoding="utf-8") if target.is_file() else None

    _history(spec_path, spec_name)
    try:
        for relative, file_text in (files or {}).items():
            _safe_file(spec_path, relative).write_text(str(file_text), encoding="utf-8")
        spec_path.write_text(new_text, encoding="utf-8")
        problems = _check(spec_path, list_path)
    except Exception as exc:
        problems = [f"{type(exc).__name__}: {exc}"]
    if problems:
        spec_path.write_text(text, encoding="utf-8")
        for target, before in touched.items():
            if before is None:
                target.unlink(missing_ok=True)
            else:
                target.write_text(before, encoding="utf-8")
        raise EditError(problems)
    return {"ok": True}


_BUDGET = re.compile(r"^\s*\[\s*budget\s*\]\s*(#.*)?$")
_MAX_USD = re.compile(r"^(\s*max_usd\s*=\s*)([^#\n]*?)(\s*(#.*)?)$")


def set_budget(spec_path: Path, spec_name: str, max_usd: float) -> dict:
    """Set ``[budget] max_usd``, changing only that line (or adding it), and keep
    the version before it in the history. The cap is not part of the spec's hash,
    so a sample of the spec still counts after it changes."""
    if not isinstance(max_usd, (int, float)) or isinstance(max_usd, bool) or max_usd < 0:
        raise EditError(["the cap must be a number of dollars, not below zero"])
    text = spec_path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    value = f"{max_usd:.2f}"
    at = next((i for i, line in enumerate(lines) if _BUDGET.match(line)), None)
    if at is None:
        # A new [budget] table goes before the first column, where the settings are.
        first = next((i for i, line in enumerate(lines) if _COLUMN.match(line)), len(lines))
        lines[first:first] = ["[budget]\n", f"max_usd = {value}\n", "\n"]
    else:
        end = next((i for i in range(at + 1, len(lines)) if _TABLE.match(lines[i]) or _COLUMN.match(lines[i])), len(lines))
        found = next((i for i in range(at + 1, end) if _MAX_USD.match(lines[i].rstrip("\n"))), None)
        if found is None:
            lines.insert(at + 1, f"max_usd = {value}\n")
        else:
            match = _MAX_USD.match(lines[found].rstrip("\n"))
            lines[found] = match.group(1) + value + match.group(3) + "\n"
    new_text = "".join(lines)
    with spec_path.open("rb") as handle:
        before = tomllib.load(handle)
    try:
        after = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as exc:
        raise EditError([f"the cap could not be written: {exc}"]) from exc
    if float(after.get("budget", {}).get("max_usd", -1)) != round(float(max_usd), 2) or \
            {k: v for k, v in after.items() if k != "budget"} != {k: v for k, v in before.items() if k != "budget"}:
        raise EditError(["the cap could not be written without touching anything else; edit the spec by hand"])
    _history(spec_path, spec_name)
    spec_path.write_text(new_text, encoding="utf-8")
    return {"ok": True, "max_usd": round(float(max_usd), 2)}


_CREDITS = re.compile(r"^\s*\[\s*budget\s*\.\s*credits\s*\]\s*(#.*)?$")


def set_credit_limits(spec_path: Path, spec_name: str, limits: dict) -> dict:
    """Set these providers' limits in ``[budget.credits]``, changing only their lines (or adding
    them). Like the cap in dollars, they are not part of the spec's hash."""
    if any(not re.fullmatch(r"[a-z0-9_-]+", p) or isinstance(n, bool) or not isinstance(n, (int, float))
           or not 0 <= n < float("inf") for p, n in limits.items()):
        raise EditError(["a credit limit must be a number, not below zero"])
    text = spec_path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    at = next((i for i, line in enumerate(lines) if _CREDITS.match(line)), None)
    if at is None:
        at = next((i for i, line in enumerate(lines) if _COLUMN.match(line)), len(lines))
        lines[at:at] = ["[budget.credits]\n", "\n"]
    for provider, n in limits.items():
        end = next((i for i in range(at + 1, len(lines)) if _TABLE.match(lines[i]) or _COLUMN.match(lines[i])), len(lines))
        line = re.compile(rf"^(\s*{re.escape(provider)}\s*=\s*)([^#\n]*?)(\s*(#.*)?)$")
        found = next((i for i in range(at + 1, end) if line.match(lines[i].rstrip("\n"))), None)
        if found is None:
            lines.insert(at + 1, f"{provider} = {n}\n")
        else:
            match = line.match(lines[found].rstrip("\n"))
            lines[found] = match.group(1) + str(n) + match.group(3) + "\n"
    new_text = "".join(lines)
    before = tomllib.loads(text)
    try:
        after = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as exc:
        raise EditError([f"the credit limit could not be written: {exc}"]) from exc
    wanted = {**before, "budget": {**before.get("budget", {}), "credits": {**before.get("budget", {}).get("credits", {}), **limits}}}
    if after != wanted:
        raise EditError(["the credit limit could not be written without touching anything else; edit the spec by hand"])
    _history(spec_path, spec_name)
    spec_path.write_text(new_text, encoding="utf-8")
    return {"ok": True, "credits": after["budget"]["credits"]}


_DEDUPE = re.compile(r"^dedupe\s*=")


def set_dedupe(spec_path: Path, spec_name: str, columns: list[str]) -> dict:
    """Set the top-level ``dedupe`` line (or remove it, with no columns), changing
    nothing else, and keep the version before it in the history. It changes the
    spec's hash: the rows that run are different, so a new sample is needed."""
    if not isinstance(columns, list) or not all(isinstance(c, str) and c.strip() for c in columns):
        raise EditError(["dedupe takes a list of column names"])
    columns = [c.strip() for c in columns]
    lines = spec_path.read_text(encoding="utf-8").splitlines(keepends=True)
    first_table = next((i for i, line in enumerate(lines) if _TABLE.match(line) or _COLUMN.match(line)), len(lines))
    at = next((i for i in range(first_table) if _DEDUPE.match(lines[i])), None)
    new_line = "dedupe = [" + ", ".join(json.dumps(c) for c in columns) + "]   # rows repeating an earlier one here are left out\n"
    if at is not None:
        if columns:
            lines[at] = new_line
        else:
            del lines[at]
    elif columns:
        # After the last top-level setting, before the first table.
        last = max((i for i in range(first_table) if re.match(r"^[A-Za-z_][\w-]*\s*=", lines[i])), default=-1)
        lines.insert(last + 1, new_line)
    new_text = "".join(lines)
    with spec_path.open("rb") as handle:
        before = tomllib.load(handle)
    try:
        after = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as exc:
        raise EditError([f"dedupe could not be written: {exc}"]) from exc
    if after.get("dedupe", []) != columns or \
            {k: v for k, v in after.items() if k != "dedupe"} != {k: v for k, v in before.items() if k != "dedupe"}:
        raise EditError(["dedupe could not be written without touching anything else; edit the spec by hand"])
    _history(spec_path, spec_name)
    spec_path.write_text(new_text, encoding="utf-8")
    return {"ok": True, "dedupe": columns}
