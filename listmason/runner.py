"""Runs a spec over a list, one column at a time.

Column by column, not row by row: a later column can read an earlier one, and
a broken column shows up after 25 calls instead of after the whole list.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import copy
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, quote_plus

from . import __version__, credits, review, table as tables
from .cache import Cache, cell_key, old_key
from .columns.base import EMPTY, ERROR, OK, SKIPPED, Context, Result
from .spec import Spec, output_names
from .template import ENV_PREFIX, Resolver, references, render

try:
    import fcntl
except ImportError:  # Windows locks files another way
    fcntl = None
    import msvcrt

NOT_RUN = "not_run"  # the cost cap was reached before this cell's turn
# A column is failing when more than this share of the cells it attempted errored.
FAILING_SHARE = 0.5
_PROVIDER_KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEBOUNCE_API_KEY")


def collect_secrets(spec: Spec, env: dict) -> tuple:
    """Every secret value the run can see: each {{env.NAME}} the spec uses and
    the provider keys, plus their URL-encoded forms. Longest first, so a secret
    that contains another is replaced whole."""
    names = {ref[len(ENV_PREFIX):] for column in spec.columns
             for alternatives in references(column) for ref in alternatives
             if ref.startswith(ENV_PREFIX)}
    values: set[str] = set()
    for name in names | set(_PROVIDER_KEYS):
        value = str(env.get(name) or "")
        if len(value) >= 6:  # shorter values are settings, and would shred ordinary text
            values |= {value, quote(value, safe=""), quote_plus(value)}
    return tuple(sorted(values, key=len, reverse=True))


def _scrubbed(obj, ctx: Context):
    if isinstance(obj, str):
        return ctx.scrub(obj)
    if isinstance(obj, dict):
        return {key: _scrubbed(value, ctx) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_scrubbed(value, ctx) for value in obj]
    return obj


def scrub_result(result: Result, ctx: Context) -> Result:
    """The backstop: no secret leaves a column type, whatever it did."""
    if not ctx.secrets:
        return result
    result.value = ctx.scrub(result.value)
    result.source = ctx.scrub(result.source)
    result.error = ctx.scrub(result.error)
    result.fields = _scrubbed(result.fields, ctx)
    result.meta = _scrubbed(result.meta, ctx)
    return result


@dataclass
class ColumnStats:
    name: str
    type: str
    ok: int = 0
    empty: int = 0
    skipped: int = 0
    error: int = 0
    not_run: int = 0
    cached: int = 0
    reviewed: int = 0  # cells that carry a reviewer's edit or rejection
    # Cells whose answer hit the token limit and may stop mid-sentence. They
    # still count as ok, which is exactly why they need their own number: the
    # old pipeline cut 24 of 25 research notes this way and nobody could see it.
    truncated: int = 0
    cost_usd: float = 0.0       # charged in this run
    list_cost_usd: float = 0.0  # what these cells cost with a cold cache
    credits: dict = field(default_factory=dict)       # used in this run, by provider
    list_credits: dict = field(default_factory=dict)  # what these cells use with a cold cache
    errors: Counter = field(default_factory=Counter)
    flags: Counter = field(default_factory=Counter)  # from Result.meta["flags"]

    @property
    def failing(self) -> bool:
        attempted = self.ok + self.empty + self.error
        return attempted > 0 and self.error / attempted > FAILING_SHARE

    def as_dict(self, rows: int) -> dict:
        return {
            "name": self.name,
            "type": self.type,
            "ok": self.ok,
            "empty": self.empty,
            "skipped": self.skipped,
            "error": self.error,
            "not_run": self.not_run,
            "cached": self.cached,
            "truncated": self.truncated,
            "reviewed": self.reviewed,
            "fill_rate": round(self.ok / rows, 3) if rows else 0.0,
            "cost_usd": round(self.cost_usd, 6),
            "credits": credits.tidy(self.credits),
            "failing": self.failing,
            "flags": [{"flag": f, "count": n} for f, n in self.flags.most_common()],
            "top_errors": [{"error": e, "count": n} for e, n in self.errors.most_common(5)],
        }


# Why a cell did not run when somebody pressed Stop.
STOP_ASKED = "stopped before this cell"
# Beside a table's runs: the run that is going, cell by cell, and a request to stop it.
LIVE_FILE = "_live.jsonl"
STOP_FILE = "_stop"


def sample_indexes(total: int, wanted: int) -> list[int]:
    """Evenly spaced rows across the whole list, so a sample is not just the
    top of the file (which is often sorted, and so unrepresentative)."""
    if wanted >= total:
        return list(range(total))
    if wanted == 1:
        return [0]
    return sorted({round(i * (total - 1) / (wanted - 1)) for i in range(wanted)})


def find_sample(out_root: Path, spec_hash: str, list_sha256: str) -> dict | None:
    """The most recent sample run of exactly this spec on exactly this list."""
    best = None
    if out_root.is_dir():
        for summary_path in out_root.glob("*/summary.json"):
            try:
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (summary.get("mode") == "sample" and summary.get("spec_hash") == spec_hash and not summary.get("picked_rows")
                    and summary.get("status") != "stopped"
                    and summary.get("list_sha256") == list_sha256 and summary.get("rows_processed", 0) > 0):
                if best is None or summary.get("finished", "") > best.get("finished", ""):
                    best = {**summary, "_dir": str(summary_path.parent)}
    return best


def apply_review(result: Result, column_name: str, names: list[str], entry: dict) -> Result | None:
    """The result with a reviewer's overrides for this row applied, or None when
    none apply. An edit always applies: it is the reviewer's own text. A
    rejection applies only while the run would write the text that was rejected."""
    patched = None
    for name in names:
        override = entry.get(name)
        if not isinstance(override, dict):
            continue
        base = name == column_name
        field_name = name[len(column_name) + 1:]
        current = result.value if base else str(result.fields.get(field_name, "") or "")
        if override.get("kind") == "reject" and " ".join(current.split()) != " ".join(str(override.get("was", "")).split()):
            continue
        if patched is None:
            patched = copy.deepcopy(result)
            patched.meta = {**(patched.meta if isinstance(patched.meta, dict) else {}), "reviewed": []}
        value = str(override.get("value", ""))
        if base:
            patched.value = value
            patched.status = OK if value.strip() else EMPTY
            patched.error = ""
        else:
            patched.fields[field_name] = value
        patched.meta["reviewed"].append(f"{override.get('kind', 'edit')}:{name}")
    return patched


def execute(
    spec: Spec,
    table: tables.Table,
    registry: dict,
    ctx: Context,
    cache: Cache,
    *,
    mode: str,
    out_root: Path,
    limit: int | None = None,
    sample_rows: int | None = None,
    refresh: set[str] | None = None,
    quiet: bool = False,
    live: Path | None = None,
    only_rows: list[int] | None = None,
    stop: Path | None = None,
    started_by: str = "agent",
    credit_limits: dict | None = None,
) -> dict:
    # Where the run stops in each provider's credits: the table's own limits unless the caller has the full set.
    limits = dict(spec.credit_limits if credit_limits is None else credit_limits)
    names_of = {p: credits.name(p) for p in credits.most_per_row(spec.columns, registry)}
    refresh = refresh or set()
    feed = _Live(live)
    if stop is not None:
        stop.unlink(missing_ok=True)  # an old request never stops a new run
    started = datetime.now(timezone.utc)
    overrides = review.load_overrides(out_root)
    ctx.secrets = collect_secrets(spec, ctx.env)

    def say(message: str) -> None:
        if not quiet:
            print(message, file=sys.stderr, flush=True)

    resolver = Resolver(table.headers)
    key_column = resolver.resolve(spec.key) if spec.key else None
    keys = tables.row_keys(table, key_column)

    if only_rows:
        # The rows a person picked, by the row numbers the output and the app show.
        wanted = set(only_rows)
        picked = [i for i in range(len(table.rows)) if table.line(i) in wanted]
    elif mode == "sample":
        picked = sample_indexes(len(table.rows), sample_rows or spec.sample_rows)
    else:
        picked = list(range(len(table.rows) if limit is None else min(limit, len(table.rows))))
    values = [dict(table.rows[i]) for i in picked]
    count = len(values)
    feed.write({"event": "start", "mode": mode, "spec": spec.name, "by": started_by,
                "started": started.timestamp(), "max_usd": spec.max_usd,
                "credit_limits": {p: n for p, n in limits.items() if p in names_of}, "credit_names": names_of,
                "columns": [{"name": c["name"], "type": c["type"]} for c in spec.columns],
                "rows": [{"row": table.line(picked[i]), "inputs": values[i]} for i in range(count)]})

    lock = threading.Lock()
    room = threading.Condition(lock)  # told whenever a lookup ends, for those waiting for its credits
    spent = 0.0
    used: dict[str, float] = {}  # credits, by provider
    held: dict[str, float] = {}  # what the lookups going on now could still use
    stopped_at = "usd"  # or the provider whose limit stopped the run
    stopped = False
    why_stopped = "cost cap reached"
    cells: list[dict] = []
    all_stats: list[ColumnStats] = []
    out_headers = list(table.headers)

    for column in spec.columns:
        module = registry[column["type"]]
        stats = ColumnStats(name=column["name"], type=column["type"])
        all_stats.append(stats)
        names = output_names(column, module)
        has_batch = callable(getattr(module, "batch", None))
        rendered: list[dict | None] = []  # per row, only kept for a type with batch()
        # A type can say its cells are never cached (written cells change outside a run).
        cache_on = bool(column.get("cache", getattr(module, "CACHE", True)))
        read_cache = cache_on and column["name"] not in refresh
        cache_days = column.get("cache_days", getattr(module, "DEFAULT_CACHE_DAYS", None))
        try:
            paid = float(module.estimate(column, 1, ctx)) > 0
        except Exception:
            paid = True  # if we cannot tell, hold it to the cap
        need = credits.most(column, registry)

        def lookup(row: dict, ref: str, for_key: bool) -> str | None:
            if ref.startswith(ENV_PREFIX):
                value = ctx.env.get(ref[len(ENV_PREFIX):], "")
                # In a cache key a secret is a fixed marker, never its value. It
                # must still be empty when unset, so {{env.X|column}} falls through
                # to the column in the key exactly as it does in the real call.
                return (f"\x00{ref}\x00" if value else "") if for_key else value
            actual = resolver.resolve(ref)
            return "" if actual is None else row.get(actual, "")

        # Plan on this thread: which rows skip, and which share a cell. Rows whose
        # rendered config is identical are one cell: it is computed and paid for
        # once, however many rows and workers there are.
        plan: list[Result | str] = []
        first_row: dict[str, int] = {}
        before: dict[str, str | None] = {}  # where a cell was kept while its price was in its key
        for i, row in enumerate(values):
            empty_input = next((ref for ref in column.get("skip_if_empty", [])
                                if not (row.get(resolver.resolve(ref)) or "").strip()), None)
            if empty_input is not None:
                plan.append(Result.skipped(f"{empty_input} is empty"))
                rendered.append(None)
                continue
            filled = next((ref for ref in column.get("skip_if_filled", [])
                           if (row.get(resolver.resolve(ref)) or "").strip()), None)
            if filled is not None:
                plan.append(Result.skipped(f"{filled} is already filled"))
                rendered.append(None)
                continue
            unmet = None
            for ref, allowed in (column.get("only_if") or {}).items():
                actual = (row.get(resolver.resolve(ref)) or "").strip()
                wanted = [allowed] if isinstance(allowed, str) else list(allowed)
                if actual.lower() not in {str(w).strip().lower() for w in wanted}:
                    unmet = f"{ref} is {actual or 'empty'}, not {' or '.join(str(w) for w in wanted)}"
                    break
            if unmet is not None:
                plan.append(Result.skipped(unmet))
                rendered.append(None)
                continue
            if has_batch:
                rendered.append(render(column, lambda r, row=row: lookup(row, r, False)))
            asked = render(column, lambda r, row=row: lookup(row, r, True))
            key = cell_key(column["type"], asked)
            before[key] = old_key(column["type"], asked)
            if not cache_on:
                key = f"{key}:{i}"  # cache = false means every row really is computed
            plan.append(key)
            first_row.setdefault(key, i)

        rows_of: dict[str, list[int]] = {}
        for i, step in enumerate(plan):
            if isinstance(step, str):
                rows_of.setdefault(step, []).append(table.line(picked[i]))
            else:
                feed.cell(column["name"], [table.line(picked[i])], step, False)

        def compute(key: str, column=column, module=module, paid=paid, need=need, before=before) -> tuple[Result, bool]:
            result, cached = _compute(key, column, module, paid, need, before.get(key))
            feed.cell(column["name"], rows_of.get(key, []), result, cached)
            return result, cached

        def _batched(column, module) -> dict[str, tuple[Result, bool]]:
            """A full run of a column with batch = true: its uncached cells go to the
            provider's batch service in one go, at its discount, and the run waits.
            Too few cells, or a batch whose upper bound could pass the cap, and
            nothing is sent this way: the ordinary path runs them, cap and all."""
            nonlocal spent
            hits: dict[str, Result] = {}
            if read_cache:
                for key in first_row:
                    hit = cache.get(key, cache_days)
                    if hit is not None:
                        hits[key] = hit
            todo = [key for key in first_row if key not in hits]
            if len(todo) < getattr(module, "BATCH_MIN", 1):
                return {}
            discount = float(getattr(module, "BATCH_DISCOUNT", 1.0))
            try:
                upper = float(module.estimate(column, len(todo), ctx)) * discount
            except Exception:
                upper = float("inf")
            if spent + upper > spec.max_usd:
                say(f"  {column['name']}: not sent as a batch, since its upper bound of ${upper:.2f} could pass "
                    f"the ${spec.max_usd:.2f} cap; running it cell by cell instead")
                return {}
            say(f"  {column['name']}: {len(todo)} cells sent to the batch service at "
                f"{int(round((1 - discount) * 100))}% off; waiting for them")
            done: dict[str, tuple[Result, bool]] = {}
            for key, hit in hits.items():
                done[key] = (hit, True)
                feed.cell(column["name"], rows_of.get(key, []), hit, True)
            configs = [render(column, lambda r, row=values[first_row[key]]: lookup(row, r, False)) for key in todo]
            # Some cells must not go in a batch (an ai cell reading the web): the ordinary path runs them.
            can = getattr(module, "batchable", None)
            if callable(can):
                kept = [(key, cfg) for key, cfg in zip(todo, configs) if can(cfg)]
                todo, configs = [k for k, _ in kept], [c for _, c in kept]
            try:
                outs = module.run_many(configs, ctx, say)
                if not isinstance(outs, list) or len(outs) != len(todo):
                    raise TypeError("run_many must return one Result per cell")
            except Exception as exc:
                outs = [Result.fail(f"batch failed: {type(exc).__name__}: {exc}") for _ in todo]
            for key, result in zip(todo, outs):
                if not isinstance(result, Result):
                    result = Result.fail(f"{column['type']}.run_many returned {type(result).__name__}", retryable=False)
                result = scrub_result(result, ctx)
                with lock:
                    spent += result.cost_usd
                if cache_on:
                    cache.put(key, column["type"], result)
                done[key] = (result, False)
                feed.cell(column["name"], rows_of.get(key, []), result, False)
            return done

        def _compute(key: str, column, module, paid, need, older) -> tuple[Result, bool]:
            nonlocal spent, stopped, why_stopped, stopped_at
            if stop is not None and not stopped and stop.exists():
                stopped, why_stopped = True, STOP_ASKED
            if stopped and why_stopped == STOP_ASKED:
                return Result(status=NOT_RUN, error=STOP_ASKED), False
            row = values[first_row[key]]
            if read_cache:
                hit = cache.get(key, cache_days) or (cache.get(older, cache_days) if older else None)
                if hit is not None:
                    return credits.recount(column, hit, registry), True
            need = {p: n for p, n in need.items() if p in limits}
            if need:
                # Its credits are set aside before the lookup, so the run never passes a limit.
                # Near one, a lookup waits for those going on: most of them will find nothing.
                with room:
                    while True:
                        if stopped:
                            return Result(status=NOT_RUN, error=why_stopped), False
                        full = next((p for p, n in need.items() if used.get(p, 0) + n > limits[p] + 1e-9), None)
                        if full:
                            stopped, stopped_at = True, full
                            why_stopped = f"{names_of[full]} credit limit reached"
                            room.notify_all()
                            return Result(status=NOT_RUN, error=why_stopped), False
                        if all(used.get(p, 0) + held.get(p, 0) + n <= limits[p] + 1e-9 for p, n in need.items()):
                            credits.add(held, need)
                            break
                        room.wait()
            if paid:
                with lock:
                    if spent >= spec.max_usd:
                        stopped = True
                        credits.add(held, need, -1)
                        room.notify_all()
                        return Result(status=NOT_RUN, error="cost cap reached"), False
            try:
                result = module.run(render(column, lambda r: lookup(row, r, False)), ctx)
                if not isinstance(result, Result):
                    result = Result.fail(f"{column['type']}.run returned {type(result).__name__}", retryable=False)
            except Exception as exc:  # the contract says never raise; do not trust it
                result = Result.fail(f"{type(exc).__name__}: {exc}")
            result = scrub_result(result, ctx)
            with room:
                spent += result.cost_usd
                credits.add(held, need, -1)
                credits.add(used, credits.of(result))
                room.notify_all()
            if cache_on:
                cache.put(key, column["type"], result)
            return result, False

        computed: dict[str, tuple[Result, bool]] = {}
        if stopped:
            computed = {key: (Result(status=NOT_RUN, error=why_stopped), False) for key in first_row}
        else:
            if mode == "run" and column.get("batch") is True and callable(getattr(module, "run_many", None)):
                computed = _batched(column, module)
            rest = [key for key in first_row if key not in computed]
            workers = max(1, int(column.get("workers", getattr(module, "DEFAULT_WORKERS", 4))))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                computed.update(zip(rest, pool.map(compute, rest)))

        # (result, came from the cache or from another row, cost charged to this row)
        results: list[tuple[Result, bool, float, dict]] = []
        for i, step in enumerate(plan):
            if isinstance(step, Result):
                results.append((step, False, 0.0, {}))
                continue
            result, from_cache = computed[step]
            owner = first_row[step] == i
            reused = from_cache or (not owner and result.status in (OK, EMPTY))
            fresh = owner and not from_cache
            results.append((result, reused, result.cost_usd if fresh else 0.0, credits.of(result) if fresh else {}))
            if owner:
                stats.list_cost_usd += result.cost_usd
                credits.add(stats.list_credits, credits.of(result))

        if has_batch and not stopped:
            # Rules that only show across rows. The type gets copies, so the
            # cached per-row results stay as they were computed.
            try:
                revised = module.batch(rendered, [copy.deepcopy(r) for r, *_ in results], ctx)
                if not isinstance(revised, list) or len(revised) != count \
                        or not all(isinstance(r, Result) for r in revised):
                    raise TypeError("batch() must return one Result per row")
                results = [(scrub_result(new, ctx), *rest)
                           for new, (_, *rest) in zip(revised, results)]
            except Exception as exc:  # per-row results still stand
                stats.errors[f"batch check did not run: {type(exc).__name__}: {exc}"[:160]] += 1
                say(f"  {stats.name}: batch check did not run ({type(exc).__name__}: {exc})")

        for i, (result, cached, charged, taken) in enumerate(results):
            row = values[i]
            entry = overrides.get(keys[picked[i]])
            if entry and not stopped:
                patched = apply_review(result, column["name"], names, entry)
                if patched is not None:
                    result = patched
                    stats.reviewed += 1
            row[column["name"]] = result.value
            for name in names[1:]:
                row[name] = str(result.fields.get(name[len(column["name"]) + 1:], "") or "")
            status = result.status if result.status in (OK, EMPTY, SKIPPED, ERROR, NOT_RUN) else ERROR
            setattr(stats, status, getattr(stats, status) + 1)
            stats.cost_usd += charged
            credits.add(stats.credits, taken)
            if cached:
                stats.cached += 1
            if status == OK and isinstance(result.meta, dict) and result.meta.get("truncated"):
                stats.truncated += 1
            if status == ERROR:
                stats.errors[result.error[:160] or "unknown error"] += 1
            if isinstance(result.meta, dict) and isinstance(result.meta.get("flags"), list):
                stats.flags.update(str(flag) for flag in result.meta["flags"])
            cell = asdict(result)
            cell.pop("retryable", None)
            cell.pop("cacheable", None)
            cells.append({"key": keys[picked[i]], "row": table.line(picked[i]), "column": column["name"],
                          "cached": cached, **cell, "status": status, "cost_usd": charged, "credits": taken})

        # The column as it will be written: after batch rules and the reviewer's
        # decisions, which can change what the live view showed a moment ago.
        feed.write({"event": "column", "column": column["name"],
                    "cells": [_live_cell(c) for c in cells if c["column"] == column["name"]]})
        for name in names:
            resolver.add(name)
        if column.get("keep", True):
            # A type whose value merely repeats its first field (ai with `fields`)
            # would write the same text twice, so only the fields are written.
            repeats = len(names) > 1 and getattr(module, "VALUE_IS_FIRST_FIELD", False)
            out_headers += names[1:] if repeats else names
        say(f"  {stats.name} ({stats.type}): {stats.ok} ok, {stats.empty} empty, {stats.skipped} skipped, "
            f"{stats.error} error, {stats.not_run} not run, {stats.cached} from cache, ${stats.cost_usd:.4f}"
            + (f", {credits.text(credits.tidy(stats.credits))}" if stats.credits else "")
            + (f", {stats.truncated} CUT OFF at the token limit" if stats.truncated else ""))

    finished = datetime.now(timezone.utc)
    out_dir = out_root / f"{started.strftime('%Y%m%d-%H%M%S')}-{mode}"
    suffix = 1
    while out_dir.exists():
        suffix += 1
        out_dir = out_root / f"{started.strftime('%Y%m%d-%H%M%S')}-{mode}-{suffix}"
    out_dir.mkdir(parents=True)

    tables.write(out_dir / "output.csv", out_headers, values)
    with (out_dir / "cells.jsonl").open("w", encoding="utf-8") as handle:
        for cell in cells:
            handle.write(json.dumps(cell, ensure_ascii=False, default=str) + "\n")
    shutil.copyfile(spec.path, out_dir / "spec.toml")
    if spec.includes:
        # The spec only names its included files, and those can change later. This
        # is the record of what actually ran: every column with the files' text in
        # place. Secrets are still {{env.NAME}} here, never their values.
        (out_dir / "spec.resolved.json").write_text(
            json.dumps({"includes": spec.includes, "columns": spec.columns}, indent=2, ensure_ascii=False),
            encoding="utf-8")

    list_cost = sum(s.list_cost_usd for s in all_stats)
    projections = [s.list_cost_usd * (float(getattr(registry[c["type"]], "BATCH_DISCOUNT", 1.0))
                                      if c.get("batch") is True else 1.0)
                   for s, c in zip(all_stats, spec.columns)]
    projected = sum(projections)
    whole: dict = {}  # the credits the whole list would use with nothing cached
    for s in all_stats:
        credits.add(whole, s.list_credits, len(table.rows) / count if count else 0)
    failing = [s.name for s in all_stats if s.failing]
    summary = {
        "listmason": __version__,
        "spec": spec.name,
        "spec_hash": spec.hash,
        "mode": mode,
        "status": ("stopped" if why_stopped == STOP_ASKED else "stopped_at_cost_cap") if stopped
        else ("failing" if failing else "complete"),
        # Columns where more than half the attempted cells errored. A run with
        # any of these is not a result to build on, and not a sample to trust.
        "failing_columns": failing,
        "list": str(table.path),
        # The list's full path, so a reader that starts somewhere else can find it.
        "list_path": str(Path(table.path).resolve()),
        "list_sha256": table.sha256,
        "includes": sorted(spec.includes),
        "rows_in_list": len(table.rows),
        "duplicates_left_out": table.duplicates,
        "dedupe": table.dedupe,
        "rows_processed": count,
        # A run of rows somebody picked, to ask a few cells again: never the sample a go is given on.
        "picked_rows": bool(only_rows),
        "cost_usd": round(spent, 6),
        "max_usd": spec.max_usd,
        # Credits, by provider, never added together: used, where the run stops, what they are called.
        "credits": credits.tidy(used),
        "credit_limits": {p: n for p, n in limits.items() if p in names_of},
        "credit_names": names_of,
        "projected_full_credits": credits.tidy(whole),
        # Which limit stopped the run: "usd", or a provider.
        "stopped_at": stopped_at if stopped and why_stopped != STOP_ASKED else "",
        # What the whole list would cost with nothing cached, from this run's
        # per-row cost. The number to check against the cap before a full run.
        # A column with batch = true is projected at the batch price a full run pays.
        "projected_full_cost_usd": round(projected / count * len(table.rows), 4) if count else 0.0,
        "started": started.isoformat(timespec="seconds"),
        "finished": finished.isoformat(timespec="seconds"),
        "seconds": round((finished - started).total_seconds(), 1),
        # Each column with its own share of the projection, so a person sees where the money would go.
        "columns": [s.as_dict(count) | {"projected_full_cost_usd": round(p / count * len(table.rows), 4) if count else 0.0}
                    for s, p in zip(all_stats, projections)],
        "new_columns": [h for h in out_headers if h not in table.headers],
        "out_dir": str(out_dir),
        "output_csv": str(out_dir / "output.csv"),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    feed.write({"event": "end", "run": out_dir.name, "status": summary["status"]})
    feed.close()
    return summary


def _live_cell(cell: dict) -> dict:
    return {"row": cell["row"], "value": cell.get("value", ""), "fields": cell.get("fields") or {},
            "status": cell.get("status"), "cost": cell.get("cost_usd") or 0, "credits": cell.get("credits") or {}, "cached": bool(cell.get("cached")),
            "error": cell.get("error", "")}


# Windows keeps everyone else from reading a locked byte, so the one it locks is far
# past the end of the file, where nothing is ever written.
_WINDOWS_LOCK_AT = 1 << 30


def _windows_lock(handle, mode: int) -> None:
    os.lseek(handle.fileno(), _WINDOWS_LOCK_AT, os.SEEK_SET)
    try:
        msvcrt.locking(handle.fileno(), mode, 1)
    finally:
        os.lseek(handle.fileno(), 0, os.SEEK_SET)


def _lock(handle) -> bool:
    """Hold the file until it is closed or this process ends. False when another run holds it."""
    try:
        if fcntl is None:
            _windows_lock(handle, msvcrt.LK_NBLCK)
        else:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def live_held(path: Path) -> bool:
    """Whether a run is writing this live file right now."""
    if not path.is_file():
        return False
    with path.open("rb") as handle:
        try:
            if fcntl is None:
                _windows_lock(handle, msvcrt.LK_NBLCK)
            else:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return True
        if fcntl is None:
            _windows_lock(handle, msvcrt.LK_UNLCK)
        else:
            fcntl.flock(handle, fcntl.LOCK_UN)
        return False


class _Live:
    """One JSON line per event, flushed at once, so another process can show the
    run while it happens. Does nothing when no path is given, or when another run
    of the same table is already writing there.

    The file stays locked for as long as the run lives, which is how the app tells
    a run that is going from one that ended or was killed."""

    def __init__(self, path: Path | None):
        self._lock = threading.Lock()
        self._handle = None
        if path is not None:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            handle = Path(path).open("a", encoding="utf-8")
            if not _lock(handle):
                handle.close()
                return
            handle.truncate(0)
            self._handle = handle

    def write(self, event: dict) -> None:
        if self._handle is None:
            return
        with self._lock:
            self._handle.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
            self._handle.flush()

    def cell(self, column: str, rows: list[int], result: Result, cached: bool) -> None:
        if self._handle is None or not rows:
            return
        self.write({"event": "cell", "column": column, "rows": rows, "value": result.value,
                    "fields": result.fields or {}, "status": result.status, "cost": 0 if cached else result.cost_usd,
                    "credits": {} if cached else credits.of(result), "cached": cached, "error": result.error})

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
