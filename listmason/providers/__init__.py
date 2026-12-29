"""Data providers, one TOML file each.

A provider file says how to reach one service (base URL, where the key goes,
how fast it may be called) and lists its actions: one call each, with the
inputs it takes, the request it sends, and the outputs it reads back. The
``enrich`` column runs any action of any provider, so adding a provider is
adding a file, not code.

Files are read from this folder (the providers ListMason ships), then from your
own folder, ``~/.listmason/providers/`` (``LISTMASON_HOME`` moves it), then from
the folder named by ``LISTMASON_PROVIDERS``, if set. A later file with the same
name replaces an earlier one, so your own copy of a shipped provider wins and an
update never overwrites it.

Templates inside a provider file are the provider's own, not the list's:
``{{key}}`` is the API key and ``{{domain}}`` is the action's input named
domain. A string that is only ``{{titles:list}}`` becomes a JSON list (split on
commas, semicolons, and new lines), and ``{{n:int}}`` a number.

The format is written down in ``docs/providers.md``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from listmason.columns.base import RESERVED_KEYS

SHIPPED = Path(__file__).parent
ENV_DIR = "LISTMASON_PROVIDERS"

PROVIDER_KEYS = {
    "name", "kinds", "site", "docs", "tested", "base_url", "key_env", "headers", "rate_per_second",
    "max_workers", "default_workers", "cost_per_hit", "credits_per_hit", "pricing", "billing", "found", "found_is", "error", "actions",
    "notes", "miss_error",
}
ACTION_KEYS = {
    "doc", "method", "path", "inputs", "optional", "clean", "json", "params", "found", "found_is",
    "value", "fields", "cost_per_hit", "credits_per_hit", "tested", "notes", "error", "poll", "then", "verdicts", "unwrap", "job",
    "miss_error",
}
POLL_KEYS = {"id", "path", "method", "json", "params", "status", "pending", "pending_error", "every", "max_wait",
             "rate_per_second", "starts", "starts_is", "pending_404"}
THEN_KEYS = {"id", "path", "method", "json", "params"}
KINDS = {"data", "verify", "send"}
# How a lookup is paid for, which orders a new waterfall: free first, then a
# monthly plan (no cost per call), then credits.
PRICING = ("free", "plan", "credits")

# What an action does, in the words a person picks it by. The app groups actions
# by job, and a waterfall chains actions that share one. `verify` marks the jobs
# whose answer is an email address a verifier can check.
JOBS = {
    "work_email": {"label": "Work email", "group": "Find", "doc": "From a LinkedIn URL, or a name and a company", "verify": True, "waterfall": True},
    "personal_email": {"label": "Personal email", "group": "Find", "doc": "From a LinkedIn URL", "verify": True, "waterfall": True},
    "any_email": {"label": "Best email, work or personal", "group": "Find", "doc": "Work first, personal when there is none", "verify": True, "waterfall": True},
    "phone": {"label": "Phone number", "group": "Find", "doc": "Mobile or direct, mostly US", "waterfall": True},
    "linkedin_url": {"label": "Person's LinkedIn URL", "group": "Find", "doc": "From an email, or a name and a company", "waterfall": True},
    "company_linkedin": {"label": "Company's LinkedIn page", "group": "Find", "doc": "From a website or a company name", "waterfall": True},
    "best_contact": {"label": "Best contact at a company", "group": "Find", "doc": "By job titles, tried in order"},
    "person": {"label": "Person profile", "group": "Enrich", "doc": "Title, seniority, location, company"},
    "company": {"label": "Company profile", "group": "Enrich", "doc": "Industry, headcount, revenue, LinkedIn page"},
    "verify_email": {"label": "Verify email", "group": "Check", "doc": "Safe, risky, invalid, or unknown"},
}
CLEANERS = ("domain", "url", "linkedin", "email", "text")
METHODS = {"GET", "POST"}

_TEMPLATE = re.compile(r"\{\{\s*([a-z][a-z0-9_]*(?:\s*\|\s*[a-z][a-z0-9_]*)*)\s*(?::\s*(list|int))?\s*\}\}")
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


class ProviderError(Exception):
    pass


# ---------------------------------------------------------------- loading


def user_dir() -> Path:
    """Where a person's own provider files go."""
    from listmason import env
    return env.home() / "providers"


def _dirs() -> list[Path]:
    dirs = [SHIPPED, user_dir()]
    extra = os.environ.get(ENV_DIR, "").strip()
    if extra:
        dirs.append(Path(extra).expanduser())
    return dirs


def _files() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for folder in _dirs():
        if folder.is_dir():
            for path in sorted(folder.glob("*.toml")):
                found[path.stem] = path
    return found


_cache: dict[Path, tuple[float, dict]] = {}
_cache_lock = threading.Lock()


def _read(path: Path) -> dict:
    mtime = path.stat().st_mtime
    with _cache_lock:
        hit = _cache.get(path)
        if hit and hit[0] == mtime:
            return hit[1]
    with path.open("rb") as handle:
        try:
            data = tomllib.load(handle)
        except tomllib.TOMLDecodeError as exc:
            raise ProviderError(f"{path.name} is not valid TOML: {exc}") from exc
    data["_path"] = str(path)
    data["_sha"] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    with _cache_lock:
        _cache[path] = (mtime, data)
    return data


def names() -> list[str]:
    return sorted(_files())


def load(name: str) -> dict:
    """The provider's file as a dict. Raises ProviderError if there is none."""
    path = _files().get(str(name).strip().lower())
    if path is None:
        known = ", ".join(names()) or "none"
        raise ProviderError(f"unknown provider {name!r}. Known: {known}")
    return _read(path)


def action(provider: dict, name: str) -> dict:
    actions = provider.get("actions") or {}
    if name not in actions:
        raise ProviderError(f"{provider.get('name', '?')} has no action {name!r}. "
                            f"Actions: {', '.join(sorted(actions))}")
    return actions[name]


def fingerprint(provider_name: str, action_name: str) -> str:
    """Changes when the provider's file changes, so a sample vouches only for the
    file it ran with and an edited action never reads an old answer from the cache."""
    try:
        return load(provider_name)["_sha"]
    except (ProviderError, OSError):
        return ""


# ---------------------------------------------------------------- checking a file


def _templates(obj) -> set[str]:
    found: set[str] = set()
    if isinstance(obj, str):
        found.update(n.strip() for m in _TEMPLATE.finditer(obj) for n in m.group(1).split("|"))
    elif isinstance(obj, dict):
        for v in obj.values():
            found |= _templates(v)
    elif isinstance(obj, list):
        for v in obj:
            found |= _templates(v)
    return found


def problems(provider: dict) -> list[str]:
    """Everything wrong with a provider file, for `listmason providers --check`
    and the tests. Never touches the network."""
    out: list[str] = []
    label = Path(provider.get("_path", "?")).name
    for key in sorted(set(provider) - PROVIDER_KEYS - {"_path", "_sha"}):
        out.append(f"{label}: unknown key {key!r}")
    if not isinstance(provider.get("name"), str):
        out.append(f"{label}: name is required")
    kinds = provider.get("kinds")
    if not isinstance(kinds, list) or not kinds or not set(kinds) <= KINDS:
        out.append(f"{label}: kinds must be a list drawn from {sorted(KINDS)}")
    base = provider.get("base_url")
    local = isinstance(base, str) and urlsplit(base).hostname in ("127.0.0.1", "localhost")
    if not isinstance(base, str) or (urlsplit(base).scheme != "https" and not local):
        out.append(f"{label}: base_url must be an https:// address")
    if not isinstance(provider.get("key_env"), str) or not _NAME.match(provider["key_env"].lower()):
        out.append(f"{label}: key_env must name an environment variable, e.g. BLITZ_API_KEY")
    headers = provider.get("headers", {})
    if not isinstance(headers, dict):
        out.append(f"{label}: headers must be a table")
    for key in ("rate_per_second", "cost_per_hit", "credits_per_hit"):
        v = provider.get(key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0):
            out.append(f"{label}: {key} must be a number, 0 or more")
    if provider.get("pricing", "credits") not in PRICING:
        out.append(f"{label}: pricing must be one of {', '.join(PRICING)}")
    for key in ("max_workers", "default_workers"):
        v = provider.get(key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 32):
            out.append(f"{label}: {key} must be a whole number from 1 to 32")
    if "miss_error" in provider and (not isinstance(provider["miss_error"], str) or not provider["miss_error"].strip()):
        out.append(f"{label}: miss_error must be the text that marks a miss in an error answer")
    actions = provider.get("actions")
    if not isinstance(actions, dict) or not actions:
        out.append(f"{label}: needs at least one [actions.NAME] table")
        return out
    for name, act in actions.items():
        where = f"{label}: actions.{name}"
        if not _NAME.match(name):
            out.append(f"{where}: action names are lowercase letters, digits, and underscores")
        if not isinstance(act, dict):
            out.append(f"{where}: must be a table")
            continue
        for key in sorted(set(act) - ACTION_KEYS):
            out.append(f"{where}: unknown key {key!r}")
        if not isinstance(act.get("doc"), str) or not act["doc"].strip():
            out.append(f"{where}: doc is required, one line saying what it returns")
        if str(act.get("method", "POST")).upper() not in METHODS:
            out.append(f"{where}: method must be GET or POST")
        if not isinstance(act.get("path"), str) or not act["path"].startswith("/"):
            out.append(f"{where}: path must start with /")
        inputs = act.get("inputs", [])
        optional = act.get("optional", [])
        if not isinstance(inputs, list) or not isinstance(optional, list) or not inputs + optional:
            out.append(f"{where}: inputs (and optional) must be lists, with at least one input between them")
            continue
        declared = set(inputs) | set(optional)
        for n in declared:
            if not isinstance(n, str) or not _NAME.match(n) or n == "key":
                out.append(f"{where}: input {n!r} must be lowercase letters, digits, and underscores, not 'key'")
        for n in sorted(RESERVED_KEYS & {d for d in declared if isinstance(d, str)}):
            hint = ": call a person's name full_name" if n == "name" else ""
            out.append(f"{where}: input {n!r} is a setting every column has, so it would be sent instead{hint}")
        clean = act.get("clean", {})
        if not isinstance(clean, dict):
            out.append(f"{where}: clean must be a table of input to cleaner")
        else:
            for n, how in clean.items():
                if n not in declared:
                    out.append(f"{where}: clean names {n!r}, which is not an input")
                if how not in CLEANERS:
                    out.append(f"{where}: clean.{n} must be one of {', '.join(CLEANERS)}")
        used = _templates(act.get("json")) | _templates(act.get("params")) | _templates(act.get("path"))
        for n in sorted(used - declared - {"key"}):
            out.append(f"{where}: {{{{{n}}}}} is used but not declared in inputs or optional")
        for n in sorted(set(inputs) - used):
            out.append(f"{where}: input {n!r} is declared but never sent")
        if "value" in act and (not isinstance(act["value"], str) or not act["value"].strip()):
            out.append(f"{where}: value must be a dotted path into the answer")
        fields = act.get("fields", {})
        if not isinstance(fields, dict) or not all(isinstance(v, str) and v for v in fields.values()):
            out.append(f"{where}: fields must be a table of output name to dotted path")
        elif any(not _NAME.match(k) for k in fields):
            out.append(f"{where}: field names are lowercase letters, digits, and underscores")
        if "value" not in act and not fields:
            out.append(f"{where}: needs a value, fields, or both")
        if "miss_error" in act and (not isinstance(act["miss_error"], str) or not act["miss_error"].strip()):
            out.append(f"{where}: miss_error must be the text that marks a miss in an error answer")
        if "job" in act and act["job"] not in JOBS:
            out.append(f"{where}: job must be one of {', '.join(JOBS)}")
        verdicts = act.get("verdicts")
        if verdicts is not None:
            if not isinstance(verdicts, dict) or not verdicts or \
                    not set(verdicts.values()) <= {"safe", "risky", "invalid", "unknown"}:
                out.append(f"{where}: verdicts must map the provider's statuses to safe, risky, invalid, or unknown")
        if "verify" in (kinds or []) and name == "verify" and not verdicts:
            out.append(f"{where}: a verifier's verify action needs a verdicts table")
        then = act.get("then")
        if then is not None:
            if not isinstance(then, dict):
                out.append(f"{where}.then: must be a table")
                continue
            if "poll" in act:
                out.append(f"{where}: takes a poll or a then, not both")
            for key in sorted(set(then) - THEN_KEYS):
                out.append(f"{where}.then: unknown key {key!r}")
            for key in ("id", "path"):
                if not isinstance(then.get(key), str) or not then[key]:
                    out.append(f"{where}.then: {key} is required")
            unknown = (_templates(then.get("json")) | _templates(then.get("params")) | _templates(then.get("path"))) - declared - {"id"}
            for n in sorted(unknown):
                out.append(f"{where}.then: {{{{{n}}}}} is not an input or {{{{id}}}}")
        poll = act.get("poll")
        if poll is not None:
            if not isinstance(poll, dict):
                out.append(f"{where}.poll: must be a table")
                continue
            for key in sorted(set(poll) - POLL_KEYS):
                out.append(f"{where}.poll: unknown key {key!r}")
            for key in ("id", "path", "status"):
                if not isinstance(poll.get(key), str) or not poll[key]:
                    out.append(f"{where}.poll: {key} is required")
            if not isinstance(poll.get("pending"), list) or not poll.get("pending"):
                out.append(f"{where}.poll: pending must list the statuses that mean not done yet")
            unknown = (_templates(poll.get("json")) | _templates(poll.get("params")) | _templates(poll.get("path"))) - declared - {"id"}
            for n in sorted(unknown):
                out.append(f"{where}.poll: {{{{{n}}}}} is not an input or {{{{id}}}}")
    return out


# ---------------------------------------------------------------- inputs


def clean(how: str, value: str) -> str:
    """Make a list's cell into what the provider expects."""
    text = str(value or "").strip()
    if not text:
        return ""
    if how == "email":
        return text.lower()
    if how == "domain":
        text = text.lower()
        if "@" in text and "/" not in text:
            text = text.rsplit("@", 1)[1]
        if "://" not in text:
            text = "http://" + text
        try:
            host = urlsplit(text).hostname or ""
        except ValueError:
            return ""
        return host[4:] if host.startswith("www.") else host
    if how in ("url", "linkedin"):
        if "://" not in text:
            text = "https://" + text
        try:
            parts = urlsplit(text)
        except ValueError:
            return ""
        host = (parts.hostname or "").lower()
        if not host or "." not in host:
            return ""
        if how == "linkedin":
            if not host.endswith("linkedin.com"):
                return ""
            return f"https://www.linkedin.com{parts.path.rstrip('/')}"
        return text
    return text


def split_list(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,;\n]", str(text or "")) if part.strip()]


def _first(names: str, values: dict) -> str:
    """``domain|company``: the first of these inputs that is not empty."""
    return next((v for n in names.split("|") if (v := str(values.get(n.strip()) or ""))), "")


def render(obj, values: dict):
    """Fill the provider's templates. A whole-string ``{{x:list}}`` or
    ``{{x:int}}`` becomes a list or a number; anything else is text. ``{{x|y}}``
    is x, or y when x is empty."""
    if isinstance(obj, str):
        whole = _TEMPLATE.fullmatch(obj.strip())
        if whole:
            raw = _first(whole.group(1), values)
            kind = whole.group(2)
            if kind == "list":
                return split_list(raw)
            if kind == "int":
                try:
                    return int(str(raw).strip())
                except ValueError:
                    return ""
            return str(raw)
        return _TEMPLATE.sub(lambda m: _first(m.group(1), values), obj)
    if isinstance(obj, dict):
        return {k: render(v, values) for k, v in obj.items()}
    if isinstance(obj, list):
        return [render(v, values) for v in obj]
    return obj


def prune(obj):
    """Drop empty strings and empty lists from tables, so an optional input the
    row does not have is left out of the request rather than sent blank."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            v = prune(v)
            if v == "" or v == [] or v == {}:
                continue
            out[k] = v
        return out
    if isinstance(obj, list):
        return [v for v in (prune(v) for v in obj) if not (v == "" or v == [] or v == {})]
    return obj


# ---------------------------------------------------------------- pacing


class _Pacer:
    """At most ``rate`` calls a second per provider and endpoint, across threads.
    Providers like Blitz count their limit per endpoint."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next: dict[str, float] = {}

    def wait(self, key: str, rate: float) -> None:
        if not rate or rate <= 0:
            return
        gap = 1.0 / rate
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next.get(key, 0.0))
            self._next[key] = slot + gap
        delay = slot - now
        if delay > 0:
            time.sleep(delay)


pacer = _Pacer()


def summary(provider: dict) -> dict:
    """What `listmason providers` prints for one provider."""
    from listmason import credits
    acts = provider.get("actions") or {}
    return {
        "name": provider.get("name"),
        "source": "shipped" if Path(provider.get("_path", "")).parent == SHIPPED else "yours",
        "path": provider.get("_path", ""),
        "kinds": provider.get("kinds"),
        "docs": provider.get("docs"),
        "tested": provider.get("tested") or "",
        "key_env": provider.get("key_env"),
        # The shipped files still say how to put credits in dollars, which is no longer done, and an edit
        # to one drops its remembered answers.
        "billing": re.sub(r" ?Set cost_per_hit to what .*$", "", provider.get("billing", "")),
        "pricing": provider.get("pricing", "credits"),
        "cost_per_hit": 0.0 if credits.by_credit(provider) else provider.get("cost_per_hit", 0.0),
        "actions": {
            n: {"doc": a.get("doc", ""), "inputs": a.get("inputs", []), "optional": a.get("optional", []),
                "outputs": (["value"] if "value" in a else []) + list((a.get("fields") or {}).keys()),
                "fields": list((a.get("fields") or {}).keys()),
                "job": a.get("job", ""),
                "credits": credits.number(credits.per_find(provider, n)),
                "tested": a.get("tested", provider.get("tested") or "")}
            for n, a in acts.items()
        },
    }


SKELETON = """\
# {title}: written by you (or your agent) from its API docs.
# The format: docs/providers.md in ListMason. Check it with `listmason providers {name}`,
# then sample it on a few rows, one of which should miss, and set `tested` to that day.

name = "{title}"
kinds = ["{kind}"]
site = "https://"
docs = "https://"
# tested = "YYYY-MM-DD"
base_url = "https://api.example.com/v1"
key_env = "{key_env}"
headers = {{ Authorization = "Bearer {{{{key}}}}" }}
pricing = "credits"     # or plan (monthly, nothing per call), or free
credits_per_hit = 1     # an action can have its own
billing = "How the provider charges, in one sentence."
# found = "found"       # if a miss comes back as a 200: the path that says whether it found anything

{action}
"""

DATA_ACTION = """\
[actions.work_email]
doc = "A work email from a LinkedIn profile URL."
job = "work_email"
method = "POST"
path = "/find-email"
inputs = ["linkedin_url"]
clean = { linkedin_url = "linkedin" }
json = { linkedin_url = "{{linkedin_url}}" }
value = "email"
fields = { status = "status" }
"""

VERIFY_ACTION = """\
[actions.verify]
doc = "Whether an address is safe to send to."
job = "verify_email"
method = "GET"
path = "/verify"
inputs = ["email"]
clean = { email = "email" }
params = { email = "{{email}}" }
value = "status"
fields = { reason = "reason" }
verdicts = { valid = "safe", catch_all = "risky", invalid = "invalid", unknown = "unknown" }
"""


def new_file(name: str, kind: str = "data") -> Path:
    """A starting file for a new provider in the person's own folder. Refuses to overwrite."""
    name = re.sub(r"[^a-z0-9_]+", "_", name.strip().lower()).strip("_")
    if not name:
        raise ProviderError("a provider needs a name, e.g. prospeo")
    if kind not in ("data", "verify"):
        raise ProviderError("kind must be data or verify")
    path = user_dir() / f"{name}.toml"
    if path.exists():
        raise ProviderError(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    title = name.replace("_", " ").title()
    path.write_text(SKELETON.format(title=title, name=name, kind=kind, key_env=f"{name.upper()}_API_KEY",
                                    action=VERIFY_ACTION if kind == "verify" else DATA_ACTION), encoding="utf-8")
    return path


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)
