"""The ``verify`` column type: is this email address safe to send to?

One call per address to a verification provider, turned into one of four plain
verdicts: ``safe``, ``risky``, ``invalid``, ``unknown``. The provider's own
detail is kept beside it.

Provider: DeBounce's single-address API. Its bulk API is not used on purpose:
it only accepts a list hosted at a public URL, and a prospect list does not
belong on one.

Lessons this encodes, each from a real run or the provider's documentation:
- A rejection for too many calls at once can arrive looking like an answer.
  Anything where ``success`` is not "1" is retried, never stored as a verdict.
- The documented limit is five calls at a time. The default is four workers,
  and more than five is refused before the run starts.
- ``unknown`` means the mail server did not answer today. It is reported but
  never cached, so the next run asks again.
- A verdict goes stale. Cached verdicts expire after 30 days unless the spec
  says otherwise.
- An address that cannot be an email address is marked invalid locally, without
  spending a credit.
"""

from __future__ import annotations

import random
import re
import threading
import time

import httpx

from .. import credits as C, providers as P
from .base import RESERVED_KEYS, Context, Result

VERDICTS = ("safe", "risky", "invalid", "unknown")

TYPE = "verify"
DEFAULT_WORKERS = 4
DEFAULT_CACHE_DAYS = 30
FIELDS = ("reason", "role", "free", "did_you_mean")

DOC = """
email           (required) the address to verify, e.g. "{{email}}". Empty skips the row.
provider        "debounce" (default), or any provider file of kind verify (`listmason providers`), e.g. "zerobounce".
key             the API key. Default: DEBOUNCE_API_KEY, or the provider file's key_env, from the environment or .env.
gsuite          true asks DeBounce to detect Google Workspace accept-all addresses. Default false.
timeout         seconds per attempt. Default 45: a slow mail server can take that long to answer.
retries         retries after the first attempt, on timeouts, rate limits, and non-answers. Default 3.
workers         at most 5 for DeBounce, which allows five calls at a time; a provider file sets its own limit. Default 4.
cache_days      how long a verdict is trusted. Default 30.
outputs         value = safe | risky | invalid | unknown.
                <column>_reason (deliverable, accept_all, bounce, disposable, spam_trap, syntax, role, unknown),
                <column>_role (true for info@, sales@), <column>_free (true for Gmail and the like),
                <column>_did_you_mean (the provider's suggested correction for a typo).
                risky is almost always a catch-all domain: the server accepts everything, so nobody
                can confirm the person exists. unknown is never cached; the next run asks again.
""".strip()

# cost_per_check is what a check cost in dollars, before credits were counted. Specs from then still have it.
KNOWN_KEYS = {"email", "cost_per_check", "provider", "key", "gsuite", "timeout", "retries"}
DEBOUNCE_URL = "https://api.debounce.io/v1/"
MAX_WORKERS = {"debounce": 5}

# Patched to near zero by the tests.
BACKOFF_BASE = 1.0
BACKOFF_CAP = 20.0
# "Maximum concurrent calls reached" can come even under the limit: DeBounce still
# counts calls it is working on after we gave up waiting. Those get their own,
# longer waits, on top of the ordinary retries (2026-11-24, 8 of 389 lost to it).
BUSY_RETRIES = 6
BUSY_WAIT = 4.0
BUSY_CAP = 30.0

_SYNTAX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s.]{2,}$")
_RESULT = {"safe to send": "safe", "risky": "risky", "invalid": "invalid", "unknown": "unknown"}
# Used only when the provider's `result` label is missing or new.
_CODE = {"1": "invalid", "2": "invalid", "3": "invalid", "4": "risky",
         "5": "safe", "6": "invalid", "7": "unknown", "8": "risky"}

_client: httpx.Client | None = None
_client_lock = threading.Lock()


def _http() -> httpx.Client:
    """One shared client: every call goes to the same host with the same key, so
    there is nothing of one row's that another row could pick up."""
    global _client
    with _client_lock:
        if _client is None:
            _client = httpx.Client(follow_redirects=False, headers={"User-Agent": "listmason-verify"})
        return _client


def _key(cfg: dict, ctx: Context) -> str:
    return str(cfg.get("key") or ctx.env.get("DEBOUNCE_API_KEY") or "").strip()


def _file(provider: str) -> dict | None:
    """A verifier's provider file, or None for DeBounce (built in) or an unknown name."""
    if provider in MAX_WORKERS:
        return None
    try:
        found = P.load(provider)
    except (P.ProviderError, OSError):
        return None
    if "verify" not in (found.get("kinds") or []) or "verify" not in (found.get("actions") or {}):
        return None
    return found


def validate(cfg: dict, ctx: Context) -> list[str]:
    problems: list[str] = []
    if not isinstance(cfg.get("email"), str) or not cfg["email"].strip():
        problems.append('email is required, e.g. email = "{{email}}"')
    provider = cfg.get("provider", "debounce")
    from_file = _file(str(provider))
    if provider not in MAX_WORKERS and from_file is None:
        known = list(MAX_WORKERS) + [n for n in P.names() if _file(n)]
        problems.append(f"unknown provider {provider!r}. Known: {', '.join(known)}")
    elif from_file is not None:
        problems += [f"the provider file has problems: {p}" for p in P.problems(from_file)]
    cost = cfg.get("cost_per_check")
    if cost is not None and (isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost < 0):
        problems.append("cost_per_check must be a number of dollars, 0 or more")
    key_env = from_file["key_env"] if from_file else "DEBOUNCE_API_KEY"
    if not cfg.get("key") and not ctx.env.get(key_env):
        problems.append(f"no API key: set {key_env} in the environment or .env, "
                        'or key = "{{env.YOUR_KEY_NAME}}"')
    workers = cfg.get("workers")
    limit = (from_file or {}).get("max_workers") or MAX_WORKERS.get(provider, 5)
    if isinstance(workers, int) and not isinstance(workers, bool) and workers > limit:
        problems.append(f"workers = {workers} is over {provider}'s limit of {limit} calls at a time")
    for key, low in (("timeout", 1), ("retries", 0)):
        value = cfg.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value < low):
            problems.append(f"{key} must be a number of at least {low}")
    if "gsuite" in cfg and not isinstance(cfg["gsuite"], bool):
        problems.append("gsuite must be true or false")
    for key in sorted(set(cfg) - KNOWN_KEYS - RESERVED_KEYS):
        problems.append(f"unknown key {key!r} for a verify column")
    return problems


def credits(cfg: dict) -> dict:
    return C.per_check(str(cfg.get("provider") or ""))


def dollars(cfg: dict, provider: str) -> float:
    """What a check costs in dollars: nothing for a verifier paid by the credit."""
    cost = cfg.get("cost_per_check")
    if C.per_check(provider) or isinstance(cost, bool) or not isinstance(cost, (int, float)):
        return 0.0
    return float(cost)


def estimate(cfg: dict, n_rows: int, ctx: Context) -> float:
    return dollars(cfg, str(cfg.get("provider") or "")) * n_rows


def _snake(label: str) -> str:
    parts = [re.sub(r"[^a-z0-9]+", "_", part.strip().lower()).strip("_") for part in str(label).split(",")]
    return "+".join(part for part in parts if part)


def _flag(value) -> str:
    return "true" if str(value).strip().lower() in ("true", "1", "yes") else "false"


def _verdict(body: dict) -> Result | None:
    """A DeBounce answer as a Result, or None when it is not an answer at all."""
    detail = body.get("debounce")
    if str(body.get("success")) != "1" or not isinstance(detail, dict) or "error" in detail:
        return None
    verdict = _RESULT.get(str(detail.get("result", "")).strip().lower()) or _CODE.get(str(detail.get("code", "")).strip())
    if verdict is None:
        return None
    reason = _snake(detail.get("reason", "")) or verdict
    fields = {"reason": reason, "role": _flag(detail.get("role")), "free": _flag(detail.get("free_email")),
              "did_you_mean": str(detail.get("did_you_mean") or "").strip()}
    meta: dict = {"code": str(detail.get("code", ""))}
    try:
        meta["balance"] = int(float(body.get("balance")))
    except (TypeError, ValueError):
        pass
    return Result(value=verdict, fields=fields, source="debounce", meta=meta,
                  cacheable=verdict != "unknown")


def run(cfg: dict, ctx: Context) -> Result:
    started = time.monotonic()
    attempts = 0
    try:
        email = str(cfg.get("email") or "").strip()
        if not email:
            return Result.skipped("empty email")
        if not _SYNTAX.match(email):
            # Free, and the same answer the provider would charge a credit for.
            return Result(value="invalid", source="local", meta={"attempts": 0},
                          fields={"reason": "syntax", "role": "false", "free": "false", "did_you_mean": ""})
        from_file = _file(str(cfg.get("provider", "debounce")))
        if from_file is not None:
            return _done(_from_file(cfg, ctx, email, from_file), 0, started)
        key = _key(cfg, ctx)
        if not key:
            return Result.fail("no DeBounce API key", retryable=False, source="debounce")

        params = {"api": key, "email": email}
        if cfg.get("gsuite") is True:
            params["gsuite"] = "true"
        timeout = float(cfg.get("timeout", 45))
        retries = int(cfg.get("retries", 3))
        last = "no answer"
        last_busy = False

        attempt = busy = 0
        while attempt <= retries:
            attempts += 1
            if busy and last_busy:
                time.sleep(min(BUSY_CAP, BUSY_WAIT * 2 ** (busy - 1)) * (0.5 + random.random()))
            elif attempt:
                time.sleep(min(BACKOFF_CAP, BACKOFF_BASE * 2 ** (attempt - 1)) * (0.5 + random.random()))
            last_busy = False
            try:
                response = _http().get(DEBOUNCE_URL, params=params, timeout=timeout)
            except httpx.TimeoutException:
                last = f"timed out after {timeout:.0f}s"
                attempt += 1
                continue
            except httpx.HTTPError as exc:
                last = f"connection failed: {type(exc).__name__}"
                attempt += 1
                continue

            try:
                body = response.json()
            except ValueError:
                body = None
            message = ""
            if isinstance(body, dict) and isinstance(body.get("debounce"), dict):
                message = str(body["debounce"].get("error") or "")

            if response.status_code == 401 or "wrong api" in message.lower():
                return _done(Result.fail("DeBounce rejected the API key", retryable=False, source="debounce"),
                             attempts, started)
            if response.status_code == 402 or "credits low" in message.lower():
                return _done(Result.fail("out of DeBounce credits", retryable=False, source="debounce"),
                             attempts, started)

            result = _verdict(body) if isinstance(body, dict) else None
            if result is not None and response.status_code == 200:
                C.put(result, C.per_check(C.DEBOUNCE, result.value))
                return _done(result, attempts, started)
            # Everything else is a non-answer: too many calls at once (which can
            # arrive as a 200 with success "0"), a server error, or a body that
            # is not a verdict. Scrub before cutting, in case the key is echoed.
            last = ctx.scrub(message or f"http {response.status_code}: {response.text}")[:160]
            if "concurrent" in message.lower() and busy < BUSY_RETRIES:
                busy += 1
                last_busy = True
            else:
                attempt += 1

        return _done(Result.fail(f"no verdict after {attempts} attempts: {last}", retryable=True,
                                 source="debounce"), attempts, started)
    except Exception as exc:  # run() must never raise
        return _done(Result.fail(ctx.scrub(f"verify failed: {type(exc).__name__}: {exc}")[:300],
                                 retryable=True, source="debounce"), attempts, started)


def _from_file(cfg: dict, ctx: Context, email: str, provider: dict) -> Result:
    """One check through a provider file's verify action, its answer mapped to
    the four verdicts by the action's ``verdicts`` table."""
    from . import enrich

    name = str(cfg.get("provider"))
    act = provider["actions"]["verify"]
    call = {"provider": name, "action": "verify", "email": email, "value": act.get("value", "status"),
            "timeout": cfg.get("timeout", 45), "retries": cfg.get("retries", 3)}
    if cfg.get("key"):
        call["key"] = cfg["key"]
    answer = enrich.run(call, ctx)
    if answer.status == "error":
        return answer
    raw = (answer.value or "").strip().lower()
    verdicts = {str(k).lower(): v for k, v in (act.get("verdicts") or {}).items()}
    verdict = verdicts.get(raw)
    if verdict is None:
        return Result.fail(f"{name} answered {raw or 'nothing'!r}, which its file does not map to a verdict",
                           retryable=True, source=name, meta={C.KEY: C.of(answer)})
    reason = _snake(answer.fields.get("reason", ""))
    if reason in ("", "ok", "none"):  # a detail that says nothing: the status itself is the reason
        reason = _snake(raw) or verdict
    fields = {"reason": reason, "role": "true" if "role" in reason else _flag(answer.fields.get("role", "")),
              "free": _flag(answer.fields.get("free", "")),
              "did_you_mean": str(answer.fields.get("did_you_mean") or "").strip()}
    return Result(value=verdict, fields=fields, source=name, meta={"raw": raw, C.KEY: C.per_check(name, verdict)},
                  cost_usd=dollars(cfg, name), cacheable=verdict != "unknown")


def _done(result: Result, attempts: int, started: float) -> Result:
    result.meta = {**(result.meta or {}), "attempts": attempts,
                   "elapsed_ms": int((time.monotonic() - started) * 1000)}
    return result
