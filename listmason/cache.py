"""Cell cache. A re-run never pays twice for the same cell.

The key is the column type plus the column's config rendered for the row, so
changing a prompt, a model, or an input value is a miss, and nothing else is.
Secrets are never part of the key: ``{{env.X}}`` stays as written.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import asdict
from pathlib import Path

from .columns.base import RESERVED_KEYS, Result


PRICES = ("cost_per_check", "cost_per_hit")
PRICED = ("enrich", "verify", "waterfall")


def cell_key(column_type: str, rendered_cfg: dict) -> str:
    # How a cell is sent (batch = true) is not what it asks, so it is not in the key.
    # Nor is what a lookup costs.
    out = {*RESERVED_KEYS, "batch", *(PRICES if column_type in PRICED else ())}
    return _digest(column_type, {k: v for k, v in rendered_cfg.items() if k not in out})


def old_key(column_type: str, rendered_cfg: dict) -> str | None:
    """The key a lookup's cell had while its price was part of it, so answers from then are
    still found. A DeBounce check without a price is looked for under the price the app filled in."""
    if column_type not in PRICED:
        return None
    semantic = {k: v for k, v in rendered_cfg.items() if k not in RESERVED_KEYS and k != "batch"}
    verifier = semantic.get("provider", "debounce") if column_type == "verify" else semantic.get("verify")
    if verifier == "debounce":
        semantic.setdefault("cost_per_check", 0.0015)
    return _digest(column_type, semantic) if set(PRICES) & set(semantic) else None


def _digest(column_type: str, semantic: dict) -> str:
    blob = json.dumps([column_type, semantic], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class Cache:
    def __init__(self, path: Path | None):
        """``path=None`` is a cache that remembers nothing (``--no-cache``)."""
        self._lock = threading.Lock()
        self._db = None
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(str(path), check_same_thread=False)
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS cells "
                "(key TEXT PRIMARY KEY, type TEXT, result TEXT, created REAL)"
            )
            self._db.commit()

    def get(self, key: str, max_age_days: float | None = None) -> Result | None:
        if self._db is None:
            return None
        with self._lock:
            row = self._db.execute("SELECT result, created FROM cells WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        if max_age_days is not None and time.time() - (row[1] or 0) > max_age_days * 86400:
            return None  # too old to trust; the fresh answer will replace it
        try:
            return Result(**json.loads(row[0]))
        except (TypeError, ValueError):
            return None  # written by an older, incompatible version

    def put(self, key: str, column_type: str, result: Result) -> None:
        if self._db is None:
            return
        # Only a value or a real "nothing there" is remembered. Errors never are:
        # a wrong key or a dead network produces errors that look permanent and
        # stop being true the moment the cause is fixed. Skipped cells cost
        # nothing to recompute.
        if result.status not in ("ok", "empty") or not result.cacheable:
            return
        blob = json.dumps(asdict(result), ensure_ascii=False, default=str)
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO cells (key, type, result, created) VALUES (?, ?, ?, ?)",
                (key, column_type, blob, time.time()),
            )
            self._db.commit()

    def close(self) -> None:
        if self._db is not None:
            with self._lock:
                self._db.close()
            self._db = None
