"""The contract every column type implements.

A column type is a module in ``listmason/columns/`` that exposes:

    TYPE: str               the value of ``type = "..."`` in a spec
    DOC: str                config keys, one per line, shown by ``listmason types``
    DEFAULT_WORKERS: int    how many rows to process at once by default

    def validate(cfg: dict, ctx: Context) -> list[str]
        ``cfg`` is the column's table from the spec, UNRENDERED (``{{...}}``
        templates intact). Return human-readable problems, [] when fine.
        Called before anything runs. Must not touch the network.

    def estimate(cfg: dict, n_rows: int, ctx: Context) -> float
        Rough upper bound in USD for ``n_rows`` rows. 0.0 when the column is free.

    def credits(cfg: dict) -> dict[str, float]   (optional)
        The most one row can use of each provider paid by the credit, e.g.
        {"fullenrich": 10}. The runner holds it to the run's credit limits. What
        a cell really used goes in its Result's meta["credits"], not in cost_usd.

    def run(cfg: dict, ctx: Context) -> Result
        ``cfg`` is the same table, fully RENDERED for one row: every string in
        it, at any depth, has had its templates replaced. Does the work for
        that one row. Must be thread-safe and must NEVER raise: failures come
        back as ``Result.fail(...)``.

    FIELDS: tuple[str, ...]      (optional)
        Extra outputs the type always writes, whatever the spec says. Each
        becomes a column "<name>_<field>" and must be in every Result.fields.

    def batch(cfgs: list, results: list[Result], ctx: Context) -> list[Result]   (optional)
        Called once per column, after every row has run, for rules that only
        show across rows (duplicates, repeated patterns). ``cfgs[i]`` is row
        i's rendered config, or None where the runner skipped the row.
        ``results`` are copies: change or replace them freely and return one
        per row. What batch adds is never cached, because it depends on which
        rows are in the run. Put ``meta["flags"]`` (a list of short names) on a
        Result and the run summary counts them per column.

    VALUE_IS_FIRST_FIELD: bool   (optional, default False)
        Set True when, with ``fields`` configured, ``Result.value`` is just a
        copy of the first field. The runner then writes only the field columns.

The runner owns everything else: reading the CSV, rendering templates,
caching, concurrency, the cost cap, and writing outputs. A column type never
reads the row, the cache, or the filesystem.

    DEFAULT_CACHE_DAYS: int      (optional)
        How long a cached cell stays good when the spec does not say. For a
        type whose answers go stale (an email's deliverability), not for one
        whose answers do not (a prompt's output).

Keys the runner handles itself, which a column type must ignore:
    name, type, workers, keep, skip_if_empty, skip_if_filled, only_if, cache, cache_days,
    outputs (which fields become columns), description (a note for people reading the table)
"""

from __future__ import annotations

from pathlib import Path
from dataclasses import dataclass, field

OK = "ok"            # produced a value
EMPTY = "empty"      # ran fine, found nothing (cached like OK)
SKIPPED = "skipped"  # did not run: a required input was empty
ERROR = "error"      # failed

RESERVED_KEYS = {"name", "type", "workers", "keep", "skip_if_empty", "skip_if_filled", "only_if", "cache", "cache_days",
                 "outputs", "description"}


@dataclass
class Result:
    """What one column produced for one row."""

    value: str = ""
    status: str = OK
    # Extra named outputs. Written as columns "<column name>_<field>".
    fields: dict[str, str] = field(default_factory=dict)
    # Provenance: the URL fetched, the endpoint called, or the model used.
    source: str = ""
    # What this one call cost in dollars. 0.0 when free, or paid in a provider's credits (credits.py).
    cost_usd: float = 0.0
    # JSON-serialisable detail for the run log: tokens, HTTP status, timings.
    # Never put a secret here.
    meta: dict = field(default_factory=dict)
    error: str = ""
    # Only meaningful when status is ERROR. Says whether trying again could
    # help (timeout, 429, 5xx) or not (bad request). Errors are never cached,
    # whichever kind: a wrong key or a dead network makes "permanent" errors
    # that stop being true the moment the cause is fixed. A real "nothing
    # there" (404, a dead page) should be Result.empty, which is cached.
    retryable: bool = True
    # False keeps a good-looking result out of the cache, for an answer that is
    # only true right now ("the mail server did not respond").
    cacheable: bool = True

    @classmethod
    def ok(cls, value: str, **kw) -> "Result":
        value = "" if value is None else str(value)
        if not value.strip() and not kw.get("fields"):
            return cls(value="", status=EMPTY, **kw)
        return cls(value=value, status=OK, **kw)

    @classmethod
    def empty(cls, **kw) -> "Result":
        return cls(value="", status=EMPTY, **kw)

    @classmethod
    def skipped(cls, reason: str = "", **kw) -> "Result":
        return cls(value="", status=SKIPPED, error=reason, **kw)

    @classmethod
    def fail(cls, error: str, retryable: bool = True, **kw) -> "Result":
        return cls(value="", status=ERROR, error=str(error)[:500], retryable=retryable, **kw)


@dataclass
class Context:
    """What the runner hands to a column type."""

    # {"model-id": {"input": usd_per_million_tokens, "output": usd_per_million_tokens}}
    pricing: dict = field(default_factory=dict)
    # Secrets and settings: the process environment merged with a .env file.
    # Specs reach these as {{env.NAME}}; a column type may also read a
    # conventional key directly, e.g. ctx.env.get("ANTHROPIC_API_KEY").
    env: dict = field(default_factory=dict)
    # True during `listmason sample`.
    sample: bool = False
    # Every secret value this run can see, longest first. Set by the runner.
    secrets: tuple = ()
    # The spec's folder, for a column type that reads a file beside the spec.
    base: Path | None = None

    def scrub(self, text: str) -> str:
        """``text`` with every secret replaced by ``***``.

        The runner scrubs every Result as a backstop, but it can only catch a
        secret that is still whole. A column type that shortens text it did not
        write (a response body, an exception message) must scrub it BEFORE
        cutting, or the cut can leave half a key behind.
        """
        if not text:
            return text
        for secret in self.secrets:
            if secret in text:
                text = text.replace(secret, "***")
        return text
