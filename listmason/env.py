"""Secrets and settings: the process environment merged with .env files."""

from __future__ import annotations

import os
from pathlib import Path


def home() -> Path:
    return Path(os.environ.get("LISTMASON_HOME", Path.home() / ".listmason"))


def blocked(exc: BaseException) -> str:
    """What to tell an agent whose sandbox keeps ListMason out of its own folder, or "" when that
    is not what went wrong. Never worked around: with the folder skipped, saved keys would look
    missing and finished cells would be paid for again."""
    import sqlite3
    import tempfile
    if not isinstance(exc, (PermissionError, sqlite3.OperationalError)):
        return ""
    try:
        home().mkdir(parents=True, exist_ok=True)
        next(home().iterdir(), None)
        with tempfile.TemporaryFile(dir=home()):
            return ""
    except OSError:
        return (f"ListMason cannot use its own folder, {home()}, where your keys and finished cells are kept. "
                "If an agent ran this, its sandbox is blocking the folder: allow it there, or run ListMason's commands outside the sandbox. "
                "See \"If your agent works in a sandbox\" in SETUP.md")


def _parse(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def save(name: str, value: str) -> Path:
    """Write one key into ~/.listmason/.env, replacing its old line, readable by you only
    (on Windows, which has no such mode, by whoever can read your user folder)."""
    import re
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", name):
        raise ValueError("a key's name is capital letters, digits, and underscores, e.g. BLITZ_API_KEY")
    value = value.strip()
    if not value or "\n" in value or "\r" in value:
        raise ValueError("the key is empty or spans several lines")
    path = home() / ".env"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    kept = [line for line in lines if line.split("=", 1)[0].strip().removeprefix("export ").strip() != name]
    kept.append(f"{name}={value}")
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def load(spec_path: Path | None = None, env_file: str | None = None) -> dict[str, str]:
    """Later sources win: ~/.listmason/.env, .env beside the spec, .env in the
    working directory, an explicit --env-file, then the real environment."""
    candidates = [home() / ".env"]
    if spec_path is not None:
        candidates.append(spec_path.resolve().parent / ".env")
    candidates.append(Path.cwd() / ".env")
    if env_file:
        candidates.append(Path(env_file))
    merged: dict[str, str] = {}
    for path in candidates:
        if path.is_file():
            merged.update(_parse(path))
    merged.update(os.environ)
    return merged
