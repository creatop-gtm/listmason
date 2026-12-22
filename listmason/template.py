"""``{{column}}`` templates.

Syntax:
    {{company_name}}                 a column from the input or an earlier column
    {{website|company_website}}      the first of these that exists and is not empty
    {{env.DEBOUNCE_API_KEY}}         a secret from the environment or .env
    \{{first_name}}                  a backslash makes a brace literal: the model
                                     or API receives {{first_name}} as written

Column names match exactly first, then loosely: case and punctuation are
ignored, so ``{{company name}}``, ``{{Company Name}}``, and ``{{company_name}}``
all find a header called "Company Name". Lists arrive with every header
convention there is, and a silent miss here produces a full run of confident
answers about nothing, so an unknown reference is an error before anything runs.
"""

from __future__ import annotations

import re
from typing import Any, Callable

# One pass, two alternatives: an escaped brace (group 1), or a template (group 2).
# Matching both in the same pass is what keeps a substituted row value from ever
# being read as an escape or a template itself.
_PATTERN = re.compile(r"\\(\{\{[^{}]*\}\}|[{}])|\{\{\s*([^{}]+?)\s*\}\}")
ENV_PREFIX = "env."


def normalise(name: str) -> str:
    # \W is Unicode-aware, so "Вебсайт" and "Société" keep their letters. An
    # ASCII-only rule reduced every non-Latin header to "" and matched them all.
    return re.sub(r"[\W_]+", "_", name.casefold()).strip("_")


def strip_templates(text: str) -> str:
    """``text`` with every well-formed template and escaped brace removed, to see what is left."""
    return _PATTERN.sub("", text)


def strings(obj: Any) -> list[str]:
    """Every string in ``obj``, at any depth."""
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for value in obj.values() for s in strings(value)]
    if isinstance(obj, (list, tuple)):
        return [s for value in obj for s in strings(value)]
    return []


def references(obj: Any) -> list[list[str]]:
    """Every template in ``obj`` (any depth), each as its list of alternatives."""
    found: list[list[str]] = []
    if isinstance(obj, str):
        for match in _PATTERN.finditer(obj):
            if match.group(2) is not None:
                found.append([part.strip() for part in match.group(2).split("|") if part.strip()])
    elif isinstance(obj, dict):
        for value in obj.values():
            found.extend(references(value))
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            found.extend(references(value))
    return found


def render(obj: Any, lookup: Callable[[str], str | None]) -> Any:
    """Copy of ``obj`` with every template replaced. ``lookup`` returns the
    value for one reference, or None to leave that reference as written."""
    if isinstance(obj, str):
        def replace(match: re.Match) -> str:
            if match.group(1) is not None:
                return match.group(1)  # \{{x}}, \{ or \} : literal
            alternatives = [p.strip() for p in match.group(2).split("|") if p.strip()]
            for ref in alternatives:
                value = lookup(ref)
                if value is None:
                    return match.group(0)
                if str(value).strip():
                    return str(value)
            return ""
        return _PATTERN.sub(replace, obj)
    if isinstance(obj, dict):
        return {key: render(value, lookup) for key, value in obj.items()}
    if isinstance(obj, list):
        return [render(value, lookup) for value in obj]
    return obj


class Resolver:
    """Maps a reference as written in a spec to the actual column name."""

    def __init__(self, headers: list[str]):
        self._exact: set[str] = set()
        self._loose: dict[str, str | None] = {}
        for header in headers:
            self.add(header)

    def add(self, name: str) -> None:
        self._exact.add(name)
        key = normalise(name)
        if not key:
            return  # a header of only symbols has no loose form
        # Two headers that normalise the same ("Website" and "website") cannot be
        # told apart loosely, so only an exact match reaches either of them.
        self._loose[key] = None if key in self._loose and self._loose[key] != name else name

    def resolve(self, ref: str) -> str | None:
        if ref in self._exact:
            return ref
        key = normalise(ref)
        return self._loose.get(key) if key else None

    @property
    def names(self) -> list[str]:
        return sorted(self._exact)
