"""The ``http`` column type: one HTTP/API call per row, one value out.

The runner renders every ``{{...}}`` template in the config before ``run`` is
called, so here the URL, headers, params, and body are already final strings.
"""

from __future__ import annotations

import json as _json
import random
import time
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx

from listmason.columns.base import RESERVED_KEYS, Context, Result

TYPE = "http"
DEFAULT_WORKERS = 8

DOC = """\
url            (required) string. http:// or https:// only. Empty after rendering skips the row.
method         string, default "GET". GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS.
headers        table of header name to string value.
params         table of query string name to value, merged into the URL's query.
json           table or array, sent as the JSON body. Not with body.
body           string, sent as the raw body. Not with json.
timeout        seconds per attempt, default 30.
extract        dotted path into the JSON response, e.g. "data.company.employees" or "results.0.name".
               Without extract the value is the response text, trimmed and capped by max_chars.
fields         table of output field name to dotted path, e.g. { employees = "data.size" }. Written as <column>_<field>.
max_chars      cap on the text value when extract is not set, default 2000.
retries        retries after the first attempt on timeouts, connection errors, 429, and 5xx, default 3.
ok_status      list of status codes treated as success, default any 2xx.
empty_status   list of status codes meaning "nothing found", default [404].
cost_per_call  USD charged per successful, non-empty call, default 0.0.
"""

METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
KNOWN_KEYS = {
    "url", "method", "headers", "params", "json", "body", "timeout", "extract",
    "fields", "max_chars", "retries", "ok_status", "empty_status", "cost_per_call",
}

DEFAULT_TIMEOUT = 30.0
DEFAULT_RETRIES = 3
DEFAULT_MAX_CHARS = 2000
DEFAULT_EMPTY_STATUS = (404,)

# Backoff before retry n (1-based) is uniform(0, BACKOFF_BASE * 2**(n-1)),
# capped at BACKOFF_MAX ("full jitter"). Tests patch these to stay fast.
BACKOFF_BASE = 0.5
BACKOFF_MAX = 30.0
RETRY_AFTER_CAP = 60.0

ERROR_BODY_CHARS = 200
MAX_REDIRECTS = 5
REDIRECT_CODES = {301, 302, 303, 307, 308}

_MISSING = object()

# ---------------------------------------------------------------- validate


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_scalar(v) -> bool:
    return isinstance(v, (str, int, float, bool))


def _status_list_problem(key: str, v) -> str | None:
    if not isinstance(v, list) or not v:
        return f"{key} must be a non-empty list of HTTP status codes"
    for code in v:
        if not isinstance(code, int) or isinstance(code, bool) or not 100 <= code <= 599:
            return f"{key} entries must be integers from 100 to 599, got {code!r}"
    return None


def validate(cfg: dict, ctx: Context) -> list[str]:
    problems: list[str] = []

    url = cfg.get("url")
    if url is None:
        problems.append("url is required")
    elif not isinstance(url, str) or not url.strip():
        problems.append("url must be a non-empty string")
    elif "{{" not in url:
        # A literal URL can be checked now; a templated one only after rendering.
        parts = urlsplit(url.strip())
        if parts.scheme.lower() not in ("http", "https"):
            problems.append("url must start with http:// or https://")
        elif not parts.hostname:
            problems.append("url has no host")

    method = cfg.get("method", "GET")
    if not isinstance(method, str) or method.upper() not in METHODS:
        problems.append(f"method must be one of {', '.join(sorted(METHODS))}")

    for key in ("headers", "params"):
        if key in cfg:
            table = cfg[key]
            if not isinstance(table, dict):
                problems.append(f"{key} must be a table")
            else:
                for name, value in table.items():
                    if not _is_scalar(value):
                        problems.append(f"{key}.{name} must be a string, number, or boolean")

    if "json" in cfg and "body" in cfg:
        problems.append("set json or body, not both")
    if "json" in cfg and not isinstance(cfg["json"], (dict, list)):
        problems.append("json must be a table or an array")
    if "body" in cfg and not isinstance(cfg["body"], str):
        problems.append("body must be a string")

    if "extract" in cfg:
        ex = cfg["extract"]
        if not isinstance(ex, str) or not ex.strip():
            problems.append("extract must be a non-empty dotted path string")

    if "fields" in cfg:
        fields = cfg["fields"]
        if not isinstance(fields, dict) or not fields:
            problems.append("fields must be a non-empty table of field name to dotted path")
        else:
            for name, path in fields.items():
                if not isinstance(path, str) or not path.strip():
                    problems.append(f"fields.{name} must be a non-empty dotted path string")

    if "timeout" in cfg:
        t = cfg["timeout"]
        if not _is_number(t) or not 0 < t <= 600:
            problems.append("timeout must be a number of seconds, more than 0 and at most 600")
    if "retries" in cfg:
        r = cfg["retries"]
        if not isinstance(r, int) or isinstance(r, bool) or not 0 <= r <= 10:
            problems.append("retries must be an integer from 0 to 10")
    if "max_chars" in cfg:
        m = cfg["max_chars"]
        if not isinstance(m, int) or isinstance(m, bool) or m < 1:
            problems.append("max_chars must be a positive integer")
    if "cost_per_call" in cfg:
        c = cfg["cost_per_call"]
        if not _is_number(c) or c < 0:
            problems.append("cost_per_call must be a number of USD, 0 or more")

    for key in ("ok_status", "empty_status"):
        if key in cfg:
            p = _status_list_problem(key, cfg[key])
            if p:
                problems.append(p)

    unknown = set(cfg) - KNOWN_KEYS - RESERVED_KEYS
    for key in sorted(unknown):
        problems.append(f"unknown key {key!r} for an http column")

    return problems


# ---------------------------------------------------------------- estimate


def estimate(cfg: dict, n_rows: int, ctx: Context) -> float:
    try:
        return max(float(cfg.get("cost_per_call", 0.0)), 0.0) * max(n_rows, 0)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------- helpers


def _as_float(v, default: float) -> float:
    try:
        f = float(v)
        return f if f > 0 else default
    except (TypeError, ValueError):
        return default


def _as_int(v, default: int, minimum: int = 0) -> int:
    try:
        i = int(v)
        return i if i >= minimum else default
    except (TypeError, ValueError):
        return default


def _scalar_str(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return "" if v is None else str(v)


def _to_cell(v) -> str:
    """Turn an extracted JSON value into a cell string."""
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return _json.dumps(v, separators=(",", ":"), ensure_ascii=False)
    return _scalar_str(v)


def _walk(doc, path: str):
    """Follow a dotted path; numeric segments index lists. _MISSING if absent."""
    cur = doc
    for seg in path.strip().split("."):
        if isinstance(cur, dict):
            if seg not in cur:
                return _MISSING
            cur = cur[seg]
        elif isinstance(cur, list):
            try:
                cur = cur[int(seg)]
            except (ValueError, IndexError):
                return _MISSING
        else:
            return _MISSING
    return cur


def _source(url: str) -> str:
    """The URL without query, fragment, or user:password, safe for logs."""
    try:
        p = urlsplit(url)
        host = p.hostname or ""
        if p.port:
            host = f"{host}:{p.port}"
        return urlunsplit((p.scheme, host, p.path, "", ""))
    except ValueError:
        return ""


def _leaf_strings(v, out: set[str]) -> None:
    """Every string (and its whitespace-separated tokens) inside a value."""
    if isinstance(v, dict):
        for x in v.values():
            _leaf_strings(x, out)
    elif isinstance(v, list):
        for x in v:
            _leaf_strings(x, out)
    elif v is not None and not isinstance(v, (dict, list)):
        s = _scalar_str(v)
        if len(s) >= 4:
            out.add(s)
        # "Bearer <token>": the bare token is what an error body echoes.
        for token in s.split():
            if len(token) >= 8:
                out.add(token)


def _own_secrets(cfg: dict, url: str) -> list[str]:
    """Second-layer redaction, after ctx.scrub: values from headers, params,
    the JSON or raw body, and the URL's query. Longest first."""
    found: set[str] = set()
    for key in ("headers", "params", "json", "body"):
        if key in cfg:
            _leaf_strings(cfg[key], found)
    try:
        query = urlsplit(url).query
    except ValueError:
        query = ""
    for _, v in parse_qsl(query, keep_blank_values=True):
        if len(v) >= 4:
            found.add(v)
    return sorted(found, key=len, reverse=True)


class _Scrubber:
    """ctx.scrub first, then our own shape-based list. Always applied to the
    whole text before any truncation, so a secret is never cut in half."""

    def __init__(self, ctx: Context | None, own: list[str]) -> None:
        self._ctx_scrub = getattr(ctx, "scrub", None)
        self._own = own
        lengths = [len(s) for s in own] + [len(s) for s in getattr(ctx, "secrets", ()) or ()]
        self.longest = max(lengths, default=0)

    def __call__(self, text: str) -> str:
        if not text:
            return text
        if self._ctx_scrub is not None:
            text = self._ctx_scrub(text)
        for s in self._own:
            text = text.replace(s, "***")
        return text

    def cut(self, text: str, n: int) -> str:
        # Scrub a window long enough that any secret starting before n is
        # whole inside it, then cut. Avoids scrubbing a multi-megabyte body.
        window = text[: n + self.longest + 1]
        return self(window)[:n]


def _snippet(resp: httpx.Response, scrub: _Scrubber) -> str:
    try:
        return scrub.cut(resp.text.strip(), ERROR_BODY_CHARS)
    except Exception:
        return ""


def _retry_after(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("retry-after")
    if raw is None:
        return None
    try:
        return min(max(float(raw.strip()), 0.0), RETRY_AFTER_CAP)
    except ValueError:
        return None  # an HTTP-date; fall back to our own backoff


def _backoff(retry_number: int) -> float:
    return random.uniform(0, min(BACKOFF_BASE * 2 ** (retry_number - 1), BACKOFF_MAX))


def _merge_params(url: str, params: dict) -> str:
    """Add params to the URL's own query; a key in params replaces that key."""
    parts = urlsplit(url)
    keep = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in params]
    query = urlencode(keep + [(str(k), _scalar_str(v)) for k, v in params.items()])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def _origin(url: str) -> tuple:
    p = urlsplit(url)
    return (p.scheme.lower(), p.hostname, p.port)


class _RedirectError(Exception):
    """A redirect we refuse to follow. The message holds no URL."""


def _send(client: httpx.Client, method: str, url: str, headers: dict, content: bytes | None,
          timeout: float, stop_status: set[int]) -> httpx.Response:
    """One attempt: the request plus up to MAX_REDIRECTS redirects, followed by
    hand so configured headers never reach another host."""
    for _ in range(MAX_REDIRECTS + 1):
        resp = client.request(method, url, headers=headers, content=content, timeout=timeout)
        if resp.status_code not in REDIRECT_CODES or resp.status_code in stop_status:
            return resp
        location = resp.headers.get("location")
        if not location:
            return resp
        target = urljoin(url, location)
        new_scheme = urlsplit(target).scheme.lower()
        if new_scheme not in ("http", "https"):
            raise _RedirectError(f"redirect to unsupported scheme {new_scheme!r}")
        if urlsplit(url).scheme.lower() == "https" and new_scheme == "http":
            raise _RedirectError("redirect downgrades https to http, refused")
        if _origin(target) != _origin(url):
            headers = {}  # every configured header stays with the original host
        if resp.status_code == 303 or (resp.status_code in (301, 302) and method != "HEAD"):
            # Browsers and httpx turn these into a bodyless GET.
            method, content = ("GET", None) if method != "HEAD" else (method, None)
            headers = {k: v for k, v in headers.items()
                       if k.lower() not in ("content-type", "content-length")}
        url = target
    raise _RedirectError(f"more than {MAX_REDIRECTS} redirects")


# ---------------------------------------------------------------- run


def run(cfg: dict, ctx: Context) -> Result:
    try:
        return _run(cfg, ctx)
    except Exception as exc:  # the contract: never raise
        return Result.fail(f"http column internal error: {type(exc).__name__}", retryable=False)


def _run(cfg: dict, ctx: Context) -> Result:
    url = cfg.get("url")
    url = url.strip() if isinstance(url, str) else ""
    if not url:
        return Result.skipped("empty url")
    try:
        parts = urlsplit(url)
        scheme, host = parts.scheme.lower(), parts.hostname
    except ValueError:
        return Result.fail("invalid url", retryable=False)
    if not scheme:
        # e.g. "acme.com": a failure, not a skip, so a missing scheme in the
        # spec is loud instead of silently skipping every row.
        return Result.fail("url must start with http:// or https://", retryable=False)
    if scheme not in ("http", "https"):
        return Result.fail(f"unsupported url scheme {scheme!r}: only http and https", retryable=False)
    if not host:
        return Result.skipped("empty url")

    scrub = _Scrubber(ctx, _own_secrets(cfg, url))
    # Scrub the whole URL first (a secret may sit in the path), then strip.
    source = scrub(_source(scrub(url)))

    method = str(cfg.get("method", "GET")).upper()
    timeout = _as_float(cfg.get("timeout"), DEFAULT_TIMEOUT)
    retries = _as_int(cfg.get("retries"), DEFAULT_RETRIES)
    max_chars = _as_int(cfg.get("max_chars"), DEFAULT_MAX_CHARS, minimum=1)
    cost = max(_as_float(cfg.get("cost_per_call"), 0.0), 0.0)
    ok_status = cfg.get("ok_status")
    empty_status = cfg.get("empty_status", list(DEFAULT_EMPTY_STATUS))
    extract = cfg.get("extract")
    fields = cfg.get("fields") if isinstance(cfg.get("fields"), dict) else {}

    headers: dict[str, str] = {}
    if isinstance(cfg.get("headers"), dict):
        headers = {str(k): _scalar_str(v) for k, v in cfg["headers"].items()}
    if isinstance(cfg.get("params"), dict) and cfg["params"]:
        # Merged by hand: httpx 0.28 replaces the URL's query with params.
        url = _merge_params(url, cfg["params"])
    content: bytes | None = None
    if "json" in cfg:
        content = _json.dumps(cfg["json"], ensure_ascii=False).encode("utf-8")
        if not any(k.lower() == "content-type" for k in headers):
            headers["Content-Type"] = "application/json"
    elif "body" in cfg:
        content = _scalar_str(cfg["body"]).encode("utf-8")
    # Status codes that end the redirect chain because the spec claims them.
    stop_status = set(empty_status) | set(ok_status or ())

    started = time.monotonic()
    attempts = 0
    last_error = ""
    resp: httpx.Response | None = None

    def meta(status: int) -> dict:
        return {
            "status": status,
            "attempts": attempts,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }

    # A fresh client per row (reused only across this row's retries and
    # redirects), so no cookie or connection state crosses from one row to
    # another. Redirects are followed by _send, never by httpx.
    with httpx.Client(follow_redirects=False) as client:
        while True:
            attempts += 1
            wait: float | None = None
            resp = None
            try:
                resp = _send(client, method, url, headers, content, timeout, stop_status)
            except httpx.TimeoutException:
                last_error = f"timeout after {timeout:g}s"
            except _RedirectError as exc:
                return Result.fail(str(exc), retryable=False, source=source, meta=meta(0))
            except httpx.InvalidURL:
                return Result.fail("invalid url", retryable=False, source=source, meta=meta(0))
            except httpx.TransportError as exc:
                # Connection refused, DNS failure, reset. str(exc) can echo
                # the URL, so scrub before cutting.
                msg = f"{type(exc).__name__}: {exc}"
                for u in (url, cfg["url"].strip()):
                    msg = msg.replace(u, source)
                last_error = scrub.cut(msg, 300)

            if resp is not None:
                status = resp.status_code
                if status in empty_status:
                    return Result.empty(source=source, meta=meta(status))
                is_ok = status in ok_status if ok_status else 200 <= status < 300
                if is_ok:
                    break
                snippet = _snippet(resp, scrub)
                last_error = f"HTTP {status}: {snippet}" if snippet else f"HTTP {status}"
                if status != 429 and status < 500:
                    return Result.fail(last_error, retryable=False, source=source, meta=meta(status))
                wait = _retry_after(resp)

            if attempts > retries:
                return Result.fail(
                    f"{last_error} (gave up after {attempts} attempts)",
                    retryable=True,
                    source=source,
                    meta=meta(resp.status_code if resp is not None else 0),
                )
            time.sleep(wait if wait is not None else _backoff(attempts))

    status = resp.status_code
    info = meta(status)

    if not extract and not fields:
        text = resp.text.strip()[:max_chars]
        result = Result.ok(text, source=source, meta=info)
    else:
        try:
            doc = resp.json()
        except ValueError:
            return Result.fail(
                f"HTTP {status}: response is not JSON, cannot extract", retryable=False,
                source=source, meta=info,
            )
        value = ""
        if extract:
            found = _walk(doc, str(extract))
            value = "" if found is _MISSING else _to_cell(found)
        out_fields: dict[str, str] = {}
        for name, path in fields.items():
            found = _walk(doc, str(path))
            if found is not _MISSING and _to_cell(found) != "":
                out_fields[str(name)] = _to_cell(found)
        # Only found, non-empty fields are kept, so a response with nothing we
        # asked for comes back EMPTY instead of OK with blank fields.
        result = Result.ok(value, fields=out_fields, source=source, meta=info)

    if result.status == "ok":
        result.cost_usd = cost
    return result
