"""The ``enrich`` column type: one action of one data provider, per row.

The provider and its actions are described in a file in ``listmason/providers/``
(or the folder named by LISTMASON_PROVIDERS), so this module knows no provider
by name. It turns the row's inputs into the provider's request, sends it
through the ``http`` column (retries, backoff, redirects, key scrubbing), and
reads the answer back as a value and named fields.

A provider that answers a miss with a 200 (Blitz's ``found: false``,
Moltsets' ``status: not_found``) declares it with ``found``, and the cell comes
back empty and costs nothing, the same as a 404.
"""

from __future__ import annotations

import time

from listmason import credits as C, providers as P
from listmason.columns import http
from listmason.columns.base import RESERVED_KEYS, Context, Result

TYPE = "enrich"
DEFAULT_WORKERS = 4

DOC = """\
provider       (required) a provider file's name, e.g. "blitz". `listmason providers` lists them and their actions.
action         (required) one of that provider's actions, e.g. "work_email".
<input>        each input the action takes, by name, e.g. linkedin_url = "{{linkedin}}". Required ones
               empty after rendering skip the row; optional ones left out are not sent.
key            the API key. Default: the provider's key_env (e.g. BLITZ_API_KEY) from the environment or .env.
fields         table of output name to dotted path, added to (or replacing) the action's own outputs.
value          dotted path for the value, replacing the action's own.
cost_per_hit   USD per call that finds something, for a provider billed in dollars a call. A provider paid by
               the credit ignores it: its credits are counted and held to a limit of their own.
timeout        seconds per attempt, default 60.
retries        retries on timeouts, 429, and 5xx, default 3.
outputs        value, plus <column>_<field> for each of the action's fields. A miss is an empty cell, cached.
"""

KNOWN_KEYS = {"provider", "action", "key", "fields", "value", "cost_per_hit", "timeout", "retries", "_provider_sha"}
DEFAULT_TIMEOUT = 60
USER_AGENT = "listmason"


def _resolve(cfg: dict):
    provider = P.load(str(cfg.get("provider", "")))
    act = P.action(provider, str(cfg.get("action", "")))
    return provider, act


def field_names(cfg: dict) -> list[str]:
    """The field outputs, for spec.output_names: the action's, then the spec's."""
    try:
        _, act = _resolve(cfg)
        names = list((act.get("fields") or {}).keys())
    except (P.ProviderError, OSError):
        names = []
    extra = cfg.get("fields")
    if isinstance(extra, dict):
        names += [n for n in extra if n not in names]
    return names


def validate(cfg: dict, ctx: Context) -> list[str]:
    problems: list[str] = []
    if not cfg.get("provider"):
        return ['provider is required, e.g. provider = "blitz". `listmason providers` lists them']
    try:
        provider = P.load(str(cfg["provider"]))
    except (P.ProviderError, OSError) as exc:
        return [str(exc)]
    file_problems = P.problems(provider)
    if file_problems:
        return [f"the provider file has problems: {p}" for p in file_problems]
    if not cfg.get("action"):
        return [f"action is required. {provider['name']}'s actions: {', '.join(sorted(provider['actions']))}"]
    try:
        act = P.action(provider, str(cfg["action"]))
    except P.ProviderError as exc:
        return [str(exc)]

    inputs, optional = act.get("inputs", []), act.get("optional", [])
    for name in inputs:
        v = cfg.get(name)
        if not isinstance(v, str) or not v.strip():
            problems.append(f'{name} is required for {cfg["provider"]}.{cfg["action"]}, e.g. {name} = "{{{{{name}}}}}"')
    for name in optional:
        if name in cfg and not isinstance(cfg[name], str):
            problems.append(f"{name} must be a string")

    key_env = provider["key_env"]
    if not cfg.get("key") and not ctx.env.get(key_env):
        problems.append(f"no API key: set {key_env} in the environment or .env, "
                        f'or key = "{{{{env.YOUR_KEY_NAME}}}}"')
    if "fields" in cfg:
        f = cfg["fields"]
        if not isinstance(f, dict) or not all(isinstance(v, str) and v.strip() for v in f.values()):
            problems.append("fields must be a table of output name to dotted path")
    if "value" in cfg and (not isinstance(cfg["value"], str) or not cfg["value"].strip()):
        problems.append("value must be a dotted path")
    c = cfg.get("cost_per_hit")
    if c is not None and (isinstance(c, bool) or not isinstance(c, (int, float)) or c < 0):
        problems.append("cost_per_hit must be a number of USD, 0 or more")
    for key, low, high in (("timeout", 1, 600), ("retries", 0, 10)):
        v = cfg.get(key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high):
            problems.append(f"{key} must be a number from {low} to {high}")
    limit = provider.get("max_workers")
    workers = cfg.get("workers")
    if limit and isinstance(workers, int) and workers > limit:
        problems.append(f"workers = {workers} is over {provider['name']}'s limit of {limit} calls at a time")

    for key in sorted(set(cfg) - KNOWN_KEYS - RESERVED_KEYS - set(inputs) - set(optional)):
        problems.append(f"unknown key {key!r} for {cfg['provider']}.{cfg['action']}. "
                        f"Its inputs: {', '.join(inputs + optional)}")
    return problems


def _cost(cfg: dict, provider: dict, act: dict) -> float:
    """What a find costs in dollars. A provider paid by the credit costs none: its credits are counted."""
    if C.by_credit(provider):
        return 0.0
    for source in (cfg, act, provider):
        c = source.get("cost_per_hit")
        if isinstance(c, (int, float)) and not isinstance(c, bool):
            return max(float(c), 0.0)
    return 0.0


def estimate(cfg: dict, n_rows: int, ctx: Context) -> float:
    try:
        provider, act = _resolve(cfg)
    except (P.ProviderError, OSError):
        return 0.0
    return _cost(cfg, provider, act) * max(n_rows, 0)


def credits(cfg: dict) -> dict:
    provider, _ = _resolve(cfg)
    return {C.stem(provider): C.per_find(provider, str(cfg["action"]))}


def _hit(value: str, expect) -> bool:
    if expect is not None:
        wanted = expect if isinstance(expect, list) else [expect]
        return value in [str(w) for w in wanted]
    return value.strip().lower() not in ("", "false", "0", "null", "none", "[]", "{}")


FOUND_FIELD = "__found"
UNWRAP_FIELD = "__unwrap"
ERROR_FIELD = "__error"
STARTS_FIELD = "__starts"
STATUS_FIELD = "__status"


def _unwrapped(result: Result, value_path, fields: dict, found_path, cost: float) -> Result:
    """Read value, fields, and found out of JSON that arrived as text."""
    import json

    raw = result.fields.pop(UNWRAP_FIELD, "")
    try:
        doc = json.loads(raw) if raw else None
    except ValueError:
        doc = None
    if not isinstance(doc, (dict, list)):
        # Plain text, not JSON: it is the value itself.
        return Result.ok(raw, source=result.source, meta=result.meta, cost_usd=cost if raw.strip() else 0.0)
    pick = lambda path: "" if (found := http._walk(doc, str(path))) is http._MISSING else http._to_cell(found)
    out = {name: pick(path) for name, path in fields.items() if pick(path) != ""}
    if found_path:
        out[FOUND_FIELD] = pick(found_path)
    value = pick(value_path) if value_path else ""
    cell = Result.ok(value, fields=out, source=result.source, meta=result.meta)
    if cell.status == "ok":
        cell.cost_usd = cost
    return cell


def run(cfg: dict, ctx: Context) -> Result:
    try:
        provider, _ = _resolve(cfg)
        if not C.by_credit(provider):
            return _run(cfg, ctx)
        # The same call decides what a find is worth, in credits instead of dollars.
        each = C.per_find(provider, str(cfg["action"]))
        result = _run(cfg, ctx, each)
        used, result.cost_usd = result.cost_usd, 0.0
        return C.put(result, {C.stem(provider): used})
    except (P.ProviderError, OSError) as exc:
        return Result.fail(str(exc), retryable=False)
    except Exception as exc:  # the contract: never raise
        return Result.fail(ctx.scrub(f"enrich failed: {type(exc).__name__}: {exc}")[:300], retryable=False)


def _run(cfg: dict, ctx: Context, each: float | None = None) -> Result:
    try:
        provider, act = _resolve(cfg)
    except (P.ProviderError, OSError) as exc:
        return Result.fail(str(exc), retryable=False)
    label = f"{cfg['provider']}.{cfg['action']}"

    values: dict[str, str] = {}
    cleaners = act.get("clean") or {}
    for name in act.get("inputs", []) + act.get("optional", []):
        raw = cfg.get(name, "")
        values[name] = P.clean(cleaners.get(name, "text"), raw)
        if name in act.get("inputs", []) and not values[name]:
            reason = "empty" if not str(raw or "").strip() else "not usable"
            return Result.skipped(f"{reason} {name}")
    if not any(values.values()):
        return Result.skipped("no inputs: " + ", ".join(act.get("optional", [])) + " all empty")

    key = str(cfg.get("key") or ctx.env.get(provider["key_env"]) or "").strip()
    if not key:
        return Result.fail(f"no API key: set {provider['key_env']}", retryable=False, source=label)
    values["key"] = key

    headers = {str(k): str(v) for k, v in P.render(provider.get("headers") or {}, values).items()}
    if not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = USER_AGENT
    base_url = provider["base_url"].rstrip("/")
    rate = float(provider.get("rate_per_second") or 0)

    def call(step: dict, extract: str | None, wanted: dict, cost: float, pace: float) -> Result:
        request: dict = {
            "url": base_url + P.render(step["path"], values),
            "method": str(step.get("method", "POST")).upper(),
            "headers": headers,
            "timeout": cfg.get("timeout", DEFAULT_TIMEOUT),
            "retries": cfg.get("retries", 3),
            "cost_per_call": cost,
        }
        for part in ("json", "params"):
            if part in step:
                request[part] = P.prune(P.render(step[part], values))
        if extract:
            request["extract"] = extract
        if wanted:
            request["fields"] = wanted
        P.pacer.wait(f"{cfg['provider']}:{step['path']}", pace)
        return http.run(request, ctx)

    fields = dict(act.get("fields") or {})
    if isinstance(cfg.get("fields"), dict):
        fields.update(cfg["fields"])
    value_path = cfg.get("value") or act.get("value")
    found_path = act.get("found", provider.get("found"))
    found_is = act.get("found_is", provider.get("found_is"))
    error_path = act.get("error", provider.get("error"))
    cost = _cost(cfg, provider, act) if each is None else each
    wanted = dict(fields)
    if found_path:
        wanted[FOUND_FIELD] = found_path
    if error_path:
        wanted[ERROR_FIELD] = error_path
    unwrap = act.get("unwrap")
    if unwrap:
        # The answer is JSON inside a text field: fetch that field alone, and read
        # value, fields, and found from what it holds.
        wanted = {UNWRAP_FIELD: unwrap, **({ERROR_FIELD: error_path} if error_path else {})}
    call_value = None if unwrap else value_path

    poll = act.get("poll")
    then = act.get("then")
    started = time.monotonic()
    if then:
        # Two calls: the first finds who or what, the second reads it by its id. Nothing
        # found by the first is a miss, and only the second is charged.
        first = call(act, None, {"id": then["id"], **({ERROR_FIELD: error_path} if error_path else {})}, 0.0, rate)
        if first.status not in ("ok", "empty") or not first.fields.get("id"):
            first.source = f"{label} ({first.source})" if first.source else label
            if first.status in ("ok", "empty"):
                if first.fields.get(ERROR_FIELD):
                    return Result.fail(ctx.scrub(f"{label}: {first.fields[ERROR_FIELD]}")[:300], retryable=False, source=label)
                return Result.empty(source=first.source, meta=first.meta)
            return first
        values["id"] = first.fields["id"]
        result = call(then, call_value, wanted, cost, rate)
    elif poll:
        # Asynchronous: the first call returns an id, then the answer is read
        # until its status is no longer pending. Only the answer is charged.
        starts = {STARTS_FIELD: poll["starts"]} if poll.get("starts") else {}
        first = call(act, None, {"id": poll["id"], **starts, **({ERROR_FIELD: error_path} if error_path else {})}, 0.0, rate)
        if first.status not in ("ok", "empty"):
            first.source = f"{label} ({first.source})" if first.source else label
            return first
        if starts and not first.fields.get(ERROR_FIELD) and not _hit(first.fields.get(STARTS_FIELD, ""), poll.get("starts_is")):
            # The provider says there is nothing to wait for.
            return Result.empty(source=label, meta=first.meta)
        if first.fields.get(ERROR_FIELD):
            return Result.fail(ctx.scrub(f"{label}: {first.fields[ERROR_FIELD]}")[:300], retryable=False, source=label)
        values["id"] = first.fields.get("id", "")
        if not values["id"]:
            return Result.fail(f"{label}: no id in the answer at {poll['id']}", retryable=True, source=label)
        every = float(poll.get("every", 3))
        max_wait = float(poll.get("max_wait", 180))
        pending = [str(p) for p in poll.get("pending", [])]
        wanted[STATUS_FIELD] = poll["status"]
        while True:
            time.sleep(every)
            result = call(poll, call_value, wanted, cost, float(poll.get("rate_per_second") or rate))
            busy = poll.get("pending_error")
            if result.status == "error" and busy and busy in result.error:
                status = "pending"  # some providers say "not ready" with an error
            elif poll.get("pending_404") and result.status == "empty" and (result.meta or {}).get("status") == 404:
                status = "pending"  # and some with a 404
            elif result.status not in ("ok", "empty"):
                break
            else:
                status = result.fields.pop(STATUS_FIELD, "")
            if status != "pending" and not any(status == p or (p and status.startswith(p)) for p in pending):
                break
            if time.monotonic() - started > max_wait:
                return Result.fail(f"{label}: still {status} after {max_wait:.0f}s", retryable=True, source=label,
                                   meta={"id_known": True})
    else:
        result = call(act, call_value, wanted, cost, rate)
    result.source = f"{label} ({result.source})" if result.source else label
    result.meta = {**(result.meta or {}), "elapsed_ms": int((time.monotonic() - started) * 1000)}

    # Some providers answer a miss with an error status and a code of its own (Prospeo's 400
    # NO_MATCH). Only a refused request counts, never one that failed on their side.
    miss = act.get("miss_error", provider.get("miss_error"))
    if miss and result.status == "error" and not result.retryable and miss in result.error:
        return Result.empty(source=result.source, meta=result.meta)
    if result.status not in ("ok", "empty"):
        return result
    result.fields.pop(STATUS_FIELD, None)
    problem = result.fields.pop(ERROR_FIELD, "")
    if problem:
        return Result.fail(ctx.scrub(f"{label}: {problem}")[:300], retryable=False, source=result.source)
    if unwrap:
        result = _unwrapped(result, value_path, fields, found_path, cost)
    found = result.fields.pop(FOUND_FIELD, "")
    if found_path and not _hit(found, found_is):
        return Result.empty(source=result.source, meta=result.meta)
    if result.status == "ok" and not result.value.strip() and not result.fields:
        return Result.empty(source=result.source, meta=result.meta)
    return result
