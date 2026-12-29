"""The ``waterfall`` column type: one job, several providers, asked in order.

A waterfall finds one thing (a work email, a phone number, a LinkedIn URL) by
asking its steps one after another and stopping at the first answer it keeps.
Each step is a provider action of the same job (``blitz.work_email``). The
column's ``inputs`` are shared: each step takes what it needs from them, and a
step that lacks a required input is passed over without a call.

For an email, ``verify`` names a verifier that checks every address a step
finds before the waterfall stops on it. With ``accept = "safe"`` only a safe
address stops it; a risky one (usually a catch-all domain) is kept as the
fallback, marked, in case no later step does better. An address already checked
for an earlier step is not checked again.

A miss on every step is an empty cell, cached like any miss. A step that fails
(a bad key, a timeout) is passed over too, but if nothing was found and any
step failed, the cell is an error, so the next run asks again.
"""

from __future__ import annotations

from listmason import credits as C, providers as P
from listmason.columns import enrich, verify as verifier
from listmason.columns.base import RESERVED_KEYS, Context, Result

TYPE = "waterfall"
DEFAULT_WORKERS = 4

DOC = """\
job            (required) what it finds: work_email, personal_email, any_email, phone, linkedin_url, company_linkedin.
inputs         (required) table of the job's inputs to the list's columns, e.g.
               { linkedin_url = "{{linkedin}}", first_name = "{{first_name}}", last_name = "{{last_name}}", domain = "{{website}}" }.
               Each step takes what it needs; name, company, and website are filled from first_name, last_name, and domain when missing.
steps          (required) the providers in order, each "provider.action", or a table { use = "blitz.work_email", off = true,
               key = "{{env.X}}" }. `listmason providers` lists the actions and their jobs.
verify         a verifier for email jobs ("debounce", "zerobounce", "millionverifier", "bouncer", "neverbounce"): each address
               found is checked before the waterfall stops on it.
accept         "safe" (default): only a safe address stops the waterfall; the best risky one is kept as a marked fallback.
               "safe_risky": a risky address stops it too.
outputs        value (what it found), <column>_found_by (the provider), <column>_tried (each step and what it said),
               and with verify <column>_check (safe, risky, unknown) and <column>_check_reason.
"""

KNOWN_KEYS = {"job", "inputs", "steps", "verify", "accept", "cost_per_check", "timeout", "_provider_sha"}
ACCEPT = {"safe": ("safe",), "safe_risky": ("safe", "risky")}
# Which kept-but-not-accepted verdict wins as the fallback.
FALLBACK_RANK = {"risky": 2, "unknown": 1}


def field_names(cfg: dict) -> list[str]:
    names = ["found_by", "tried"]
    if cfg.get("verify"):
        names += ["check", "check_reason"]
    return names


# ---------------------------------------------------------------- steps and inputs


def _steps(cfg: dict) -> list[dict]:
    """The steps as tables: {"use", "provider", "action", ...}, switched-off ones included."""
    out = []
    for step in cfg.get("steps") or []:
        if isinstance(step, str):
            step = {"use": step}
        if not isinstance(step, dict):
            continue
        use = str(step.get("use", ""))
        provider, _, action = use.partition(".")
        out.append({**step, "use": use, "provider": provider, "action": action})
    return out


def _input(inputs: dict, name: str) -> str:
    """One action input from the shared inputs, with the usual stand-ins."""
    def get(key: str) -> str:
        return str(inputs.get(key) or "").strip()

    if get(name):
        return get(name)
    whole = get("full_name") or get("name")   # "name" in specs written before 2026-12-22
    if name in ("full_name", "name"):
        return whole or " ".join(p for p in (get("first_name"), get("last_name")) if p)
    if name in ("first_name", "last_name") and whole:
        parts = whole.split()
        return parts[0] if name == "first_name" else " ".join(parts[1:])
    if name in ("domain", "website"):
        return get("website") or get("domain")
    if name in ("company", "company_name"):
        return get("company_name") or get("company") or get("domain") or get("website")
    return ""


def _resolve(step: dict):
    provider = P.load(step["provider"])
    return provider, P.action(provider, step["action"])


# ---------------------------------------------------------------- validate and estimate


def validate(cfg: dict, ctx: Context) -> list[str]:
    problems: list[str] = []
    job = cfg.get("job")
    if job not in P.JOBS:
        return [f"job must be one of {', '.join(k for k, v in P.JOBS.items() if v.get('waterfall'))}"]
    inputs = cfg.get("inputs")
    if not isinstance(inputs, dict) or not inputs or not all(isinstance(v, str) for v in inputs.values()):
        problems.append('inputs must be a table of input name to column, e.g. inputs = { linkedin_url = "{{linkedin}}" }')
        inputs = {}
    steps = _steps(cfg)
    if not steps:
        problems.append('steps must list at least one provider action, e.g. steps = ["blitz.work_email"]')
    given = {k: "x" for k, v in inputs.items() if isinstance(v, str) and v.strip()}
    runnable = 0
    for step in steps:
        label = step["use"] or "?"
        try:
            provider, act = _resolve(step)
        except (P.ProviderError, OSError) as exc:
            problems.append(f"step {label}: {exc}")
            continue
        if act.get("job") != job:
            problems.append(f"step {label} does not find {job} (its job is {act.get('job') or 'not set'})")
            continue
        if step.get("off"):
            continue
        missing = [i for i in act.get("inputs", []) if not _input(given, i)]
        if not missing:
            runnable += 1
        key_env = provider["key_env"]
        if not step.get("key") and not ctx.env.get(key_env):
            problems.append(f"{provider['name']} has no key: set {key_env} in your .env, or switch the step off")
        c = step.get("cost_per_hit")
        if c is not None and (isinstance(c, bool) or not isinstance(c, (int, float)) or c < 0):
            problems.append(f"step {label}: cost_per_hit must be a number of USD, 0 or more")
    if steps and not runnable:
        problems.append("no switched-on step can run with these inputs; each needs: "
                        + "; ".join(f"{s['use']} needs {', '.join(_needs(s))}" for s in steps if not s.get("off")))
    if cfg.get("verify"):
        if not P.JOBS.get(job, {}).get("verify"):
            problems.append(f"verify only works on email jobs, not {job}")
        name = str(cfg["verify"])
        if name not in verifier.MAX_WORKERS and verifier._file(name) is None:
            problems.append(f"unknown verifier {name!r}")
        cost = cfg.get("cost_per_check")
        if cost is not None and (isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost < 0):
            problems.append("cost_per_check must be a number of dollars, 0 or more")
        from_file = verifier._file(name)
        key_env = from_file["key_env"] if from_file else "DEBOUNCE_API_KEY"
        if not ctx.env.get(key_env):
            problems.append(f"the verifier has no key: set {key_env} in your .env")
    if cfg.get("accept", "safe") not in ACCEPT:
        problems.append('accept must be "safe" or "safe_risky"')
    for key in sorted(set(cfg) - KNOWN_KEYS - RESERVED_KEYS):
        problems.append(f"unknown key {key!r} for a waterfall column")
    return problems


def _needs(step: dict) -> list[str]:
    try:
        return list(_resolve(step)[1].get("inputs", [])) or ["nothing"]
    except (P.ProviderError, OSError):
        return ["?"]


def estimate(cfg: dict, n_rows: int, ctx: Context) -> float:
    """The worst case: every step reached, every find checked."""
    per_row = 0.0
    for step in _steps(cfg):
        if step.get("off"):
            continue
        try:
            provider, act = _resolve(step)
        except (P.ProviderError, OSError):
            continue
        per_row += enrich._cost(step, provider, act)
        if cfg.get("verify"):
            per_row += verifier.dollars(cfg, str(cfg["verify"]))
    return per_row * max(n_rows, 0)


def credits(cfg: dict) -> dict:
    """The worst case too, for each provider paid by the credit."""
    total: dict = {}
    for step in _steps(cfg):
        if step.get("off"):
            continue
        try:
            C.add(total, enrich.credits(step))
        except (P.ProviderError, OSError):
            continue
        if cfg.get("verify"):
            C.add(total, C.per_check(str(cfg["verify"])))
    return total


# ---------------------------------------------------------------- run


def run(cfg: dict, ctx: Context) -> Result:
    used: dict = {}  # each provider's credits, whatever the steps come to
    try:
        result = _run(cfg, ctx, used)
    except Exception as exc:  # the contract: never raise
        result = Result.fail(ctx.scrub(f"waterfall failed: {type(exc).__name__}: {exc}")[:300], retryable=True)
    return C.put(result, used)


def _run(cfg: dict, ctx: Context, used: dict) -> Result:
    inputs = cfg.get("inputs") or {}
    accept = ACCEPT.get(cfg.get("accept", "safe"), ACCEPT["safe"])
    check_with = str(cfg.get("verify") or "")
    cost = 0.0
    tried: list[str] = []
    errors: list[str] = []
    checked: dict[str, Result] = {}
    fallback: tuple | None = None   # (rank, value, provider name, check result)
    ran = 0

    for step in _steps(cfg):
        if step.get("off"):
            continue
        try:
            provider, act = _resolve(step)
        except (P.ProviderError, OSError) as exc:
            errors.append(f"{step['use']}: {exc}")
            continue
        name = provider["name"]
        call = {"provider": step["provider"], "action": step["action"]}
        missing = []
        for i in act.get("inputs", []):
            call[i] = _input(inputs, i)
            if not call[i]:
                missing.append(i)
        if missing:
            tried.append(f"{name}: needs {', '.join(missing)}")
            continue
        for i in act.get("optional", []):
            value = _input(inputs, i)
            if value:
                call[i] = value
        for key in ("key", "cost_per_hit"):
            if key in step:
                call[key] = step[key]
        if "timeout" in cfg:
            call["timeout"] = cfg["timeout"]

        ran += 1
        found = enrich.run(call, ctx)
        cost += found.cost_usd or 0.0
        C.add(used, C.of(found))
        if found.status == "error":
            errors.append(f"{name}: {found.error}")
            tried.append(f"{name}: error")
            continue
        value = (found.value or "").strip()
        if found.status != "ok" or not value:
            tried.append(f"{name}: none")
            continue

        if not check_with:
            tried.append(f"{name}: found")
            return _found(value, name, tried, cost, None)

        key = value.lower()
        if key not in checked:
            checked[key] = verifier.run({"provider": check_with, "email": value,
                                         "cost_per_check": cfg.get("cost_per_check") or 0}, ctx)
            cost += checked[key].cost_usd or 0.0
            C.add(used, C.of(checked[key]))
        check = checked[key]
        if check.status == "error":
            # The verifier could not answer: keep the address on its shape alone,
            # marked, and ask again next run.
            tried.append(f"{name}: found, not checked")
            return _found(value, name, tried, cost, check, unchecked=True)
        verdict = check.value
        tried.append(f"{name}: {verdict}")
        if verdict in accept:
            return _found(value, name, tried, cost, check)
        rank = FALLBACK_RANK.get(verdict, 0)
        if rank and (fallback is None or rank > fallback[0]):
            fallback = (rank, value, name, check)

    if fallback is not None:
        _, value, name, check = fallback
        result = _found(value, name, tried, cost, check)
        result.meta["flags"] = ["fallback"]
        result.cacheable = check.value != "unknown"
        return result
    if errors and not any(t.endswith((": none", ": invalid")) for t in tried):
        return Result.fail("; ".join(errors)[:400], retryable=True, cost_usd=cost,
                           meta={"tried": tried, "steps_run": ran})
    if not ran:
        return Result.skipped("no step had the inputs it needs: " + "; ".join(tried))
    # A miss keeps its trail in the output too: it is the row where "who was asked" matters most.
    return Result.empty(cost_usd=cost, source=" → ".join(t.split(":")[0] for t in tried),
                        fields={"tried": "; ".join(tried)}, meta={"tried": tried, "steps_run": ran})


def _found(value: str, name: str, tried: list[str], cost: float, check: Result | None,
           unchecked: bool = False) -> Result:
    fields = {"found_by": name, "tried": "; ".join(tried)}
    if check is not None:
        fields["check"] = "unchecked" if unchecked else check.value
        fields["check_reason"] = "" if unchecked else str((check.fields or {}).get("reason", ""))
    return Result(value=value, fields={k: v for k, v in fields.items() if v != ""}, source=name,
                  cost_usd=cost, meta={"tried": tried}, cacheable=not unchecked)
