"""Credits: what a provider sold by the credit uses, counted in its own units.

Money and credits are kept apart. A dollar amount (``Result.cost_usd``, held to
``budget.max_usd``) is what AI models and other calls billed in dollars cost. A
provider paid by the credit is never turned into dollars: each one has its own
count and its own limit, and two providers' credits are never added together.

A count is a dict of provider file name to credits, ``{"fullenrich": 10}``. A
Result carries its own in ``meta["credits"]``.
"""

from __future__ import annotations

import math
import tomllib
from functools import lru_cache
from pathlib import Path

from . import providers as P
from .columns.base import Result

KEY = "credits"
DEBOUNCE = "debounce"  # built in, so it has no provider file
# The limit a full run gets when the table does not set one: what the sample projects and a
# fifth more, and never less than this many finds to spare.
SPARE = 1.2
SPARE_FINDS = 10


@lru_cache(maxsize=1)
def _rates() -> dict:
    with Path(__file__).with_name("credits.toml").open("rb") as handle:
        return tomllib.load(handle)


def stem(provider: dict) -> str:
    return Path(provider.get("_path", "")).stem.lower()


def by_credit(provider: dict) -> bool:
    return provider.get("pricing", "credits") == "credits"


def per_find(provider: dict, action: str) -> float:
    """What one find of this action uses; 0 for a provider that is free or on a plan."""
    if not by_credit(provider):
        return 0.0
    act = (provider.get("actions") or {}).get(action) or {}
    for own in (act, provider):
        if "credits_per_hit" in own:
            return float(own["credits_per_hit"])
    rates = _rates().get(stem(provider), {})
    return float(rates.get(action, rates.get("default", 1)))


def per_check(verifier: str, verdict: str = "") -> dict:
    """What one email check uses, {} for a verifier not paid by the credit."""
    verifier = verifier or DEBOUNCE
    rates = _rates().get(verifier, {})
    if verdict in rates:
        return tidy({verifier: rates[verdict]})
    if verifier == DEBOUNCE:
        return tidy({DEBOUNCE: rates["default"]})
    try:
        return tidy({verifier: per_find(P.load(verifier), "verify")})
    except (P.ProviderError, OSError):
        return {}


def name(provider: str) -> str:
    """How people write a provider: "FullEnrich" for "fullenrich"."""
    if provider == DEBOUNCE:
        return "DeBounce"
    try:
        return str(P.load(provider).get("name") or provider)
    except (P.ProviderError, OSError):
        return provider


def known(provider: str) -> bool:
    return provider == DEBOUNCE or provider in P.names()


# ---------------------------------------------------------------- counts


def number(n: float) -> int | float:
    n = round(float(n), 2)
    return int(n) if n == int(n) else n


def tidy(counts: dict) -> dict:
    return {p: number(n) for p, n in counts.items() if n and round(float(n), 2)}


def add(into: dict, counts: dict, times: float = 1) -> dict:
    for provider, n in counts.items():
        into[provider] = into.get(provider, 0) + n * times
    return into


def of(result: Result) -> dict:
    found = result.meta.get(KEY) if isinstance(result.meta, dict) else None
    return found if isinstance(found, dict) else {}


def put(result: Result, counts: dict) -> Result:
    result.meta = {**(result.meta or {}), KEY: tidy(counts)}
    return result


def text(counts: dict) -> str:
    """ "3,880 FullEnrich credits, 975 DeBounce credits" """
    return ", ".join(f"{number(n):,} {name(p)} credits" for p, n in counts.items())


# ---------------------------------------------------------------- a column, a table


def most(column: dict, registry: dict) -> dict:
    """The most one row of this column can use."""
    ask = getattr(registry.get(column.get("type")), "credits", None)
    if not callable(ask):
        return {}
    try:
        return tidy(ask(column))
    except Exception:  # validate() is where a broken column is reported
        return {}


def most_per_row(columns: list, registry: dict) -> dict:
    total: dict = {}
    for column in columns:
        add(total, most(column, registry))
    return total


def recount(column: dict, result: Result, registry: dict) -> Result:
    """A cell remembered from before credits were counted, which had its email checks and any
    priced lookups in dollars: the same cell with what it used in credits instead."""
    if KEY in (result.meta or {}):
        return result
    row = most(column, registry)
    if not row:
        return result
    kind, used = column["type"], {}
    if kind == "waterfall":
        tried = {}
        for line in (result.meta or {}).get("tried") or []:
            who, _, said = str(line).partition(": ")
            tried[who] = said
        for step in column.get("steps") or []:
            use = step if isinstance(step, str) else step.get("use", "")
            provider, _, action = use.partition(".")
            said = tried.get(name(provider), "")
            if not said or said.startswith(("needs ", "none", "error")):
                continue
            add(used, {provider: per_find(P.load(provider), action)})
            if column.get("verify") and said != "found, not checked":
                add(used, per_check(column["verify"], said))
    elif kind == "verify":
        used = {} if result.source == "local" else per_check(str(column.get("provider") or ""), result.value)
    elif result.status == "ok":
        used = row
    result.cost_usd = 0.0
    return put(result, used)


def counted(summary: dict, columns: list, registry: dict) -> bool:
    """False for a sample made before credits were counted, of a table that uses them: it says
    nothing about how many a full run needs, and has some of them in its dollars."""
    return "projected_full_credits" in summary or not most_per_row(columns, registry)


def plan(sample: dict | None, columns: list, registry: dict, rows: int, written: dict) -> list[dict]:
    """Per provider, what a full run of ``rows`` rows is expected to use and where it stops.

    ``limit`` is the table's own (``written``) when it has one, else the default. ``low`` marks
    one of the table's own that is under what the sample projects: the run must not start on it."""
    out = []
    scale = rows / max(1, int((sample or {}).get("rows_in_list") or rows))
    projected = (sample or {}).get("projected_full_credits") or {}
    for provider, per_row in most_per_row(columns, registry).items():
        expected = float(projected.get(provider, 0)) * scale
        spare = max(expected * SPARE, expected + SPARE_FINDS * per_row)
        default = number(min(per_row * rows, math.ceil(round(spare, 6))))
        own = written.get(provider)
        uses = [{"name": c["name"], "each": number(n)} for c in columns if (n := most(c, registry).get(provider))]
        out.append({"provider": provider, "name": name(provider), "expected": number(expected), "default": default,
                    "limit": default if own is None else number(own), "own": own is not None,
                    "low": own is not None and own < number(expected), "columns": uses})
    return out


def pricing(column: dict) -> str:
    """How a lookup column is paid for: "credits", "plan", "free", or "" for any other column."""
    kinds = set()
    uses = {"enrich": [column.get("provider")], "verify": [column.get("provider") or DEBOUNCE],
            "waterfall": [(s if isinstance(s, str) else s.get("use", "")).partition(".")[0]
                          for s in column.get("steps") or [] if isinstance(s, str) or not s.get("off")]
            + [column.get("verify")]}.get(column.get("type"), [])
    for provider in filter(None, uses):
        try:
            kinds.add("credits" if provider == DEBOUNCE else P.load(str(provider)).get("pricing", "credits"))
        except (P.ProviderError, OSError):
            pass
    return next((k for k in ("credits", "plan", "free") if k in kinds), "")
