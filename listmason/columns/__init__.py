"""Column type registry."""

from __future__ import annotations

import importlib

_MODULES = ("ai", "http", "fetch", "check", "verify", "normalize", "name_email", "written", "enrich", "waterfall")


def registry() -> dict:
    """Map of type name to module, for every column type that imports cleanly."""
    found = {}
    for name in _MODULES:
        module = importlib.import_module(f"listmason.columns.{name}")
        found[module.TYPE] = module
    return found
