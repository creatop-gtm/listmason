"""The ``fetch`` column type: one web page per row, returned as clean markdown.

Static first, browser second. The static pass downloads the HTML with httpx and
runs trafilatura main-content extraction, which strips cookie banners, nav, and
footers. Measured on the precedent (Scripts/personalize.py), that alone covers
about 95% of company sites; most failures were consent overlays and bot walls,
not JavaScript. A real browser (Playwright) is only an escalation for the thin
tail, and its HTML goes back through the same extraction so the output is
uniform.

URLs may come from untrusted lists, so every request goes through one guard:
http(s) only, never a blocked domain, and never a host that resolves to a
non-public address. The static path checks the addresses at connect time and
connects to exactly the address it checked, so DNS rebinding cannot slip in
between. The browser path checks every request the page makes, but Chromium
does its own resolving, so there the resolve-then-connect race remains.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from html.parser import HTMLParser
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpcore
import httpx

from .base import RESERVED_KEYS, Context, Result

TYPE = "fetch"
DEFAULT_WORKERS = 4

DOC = """\
url               required. Page to fetch. A bare domain (acme.com) gets https:// in front.
max_chars         optional, default 3000. Cap on the returned markdown, shared across all pages.
timeout           optional, default 20. Seconds per HTTP request.
escalate          optional, default "auto". What to do when the page is thin (too little text).
                    "auto" = re-fetch in headless Chromium via Playwright, if installed; every request it makes is guarded.
                    "none" = never.
                    "lightpanda" = re-fetch with Lightpanda. UNGUARDED: its redirects and scripts are not checked against the block list or private hosts. Opt-in only.
paths             optional list, e.g. ["/about", "/pricing"]. Extra pages on the same site, appended under "## <path>" headings.
extract           optional, default "text". "headings" returns each page's address, title, H1s, and H2s instead of its text,
                    one page per line as "URL: ... | Title: ... | H1: ... | H2s: ...", pages joined by " ||| ".
                    The shape Clay's page scraper gave an SEO audit prompt.
follow            optional, default 0. Also read up to this many pages the homepage links to on the same site.
blocked_domains   optional list. Added to the built-in block list (linkedin, facebook, instagram, x, twitter, tiktok).
outputs           value = markdown. source = final URL after redirects. meta: status, backend, chars, elapsed_ms, thin."""

DEFAULT_MAX_CHARS = 3000
DEFAULT_TIMEOUT = 20.0
MAX_DOWNLOAD_BYTES = 3 * 1024 * 1024
BROWSER_TIMEOUT = 30  # seconds, for either escalation backend
ESCALATE_VALUES = ("auto", "none", "lightpanda")
KNOWN_KEYS = {"url", "max_chars", "timeout", "escalate", "paths", "blocked_domains", "extract", "follow"}

DEFAULT_BLOCKED = ("linkedin.com", "facebook.com", "instagram.com", "x.com", "twitter.com", "tiktok.com")

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


# --- The guard -----------------------------------------------------------------

class _Refused(Exception):
    """A URL we will not fetch."""

    def __init__(self, reason: str, blocked: bool):
        super().__init__(reason)
        self.reason = reason
        self.blocked = blocked


def normalize_url(raw: str) -> str:
    """Trim, and put https:// in front of a bare domain. Returns "" for empty input."""
    url = (raw or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if "://" not in url:
        return "https://" + url
    return url


def _normalize_domain(d: str) -> str:
    d = d.strip().lower()
    if "://" in d:
        d = urlsplit(d).hostname or ""
    return d.lstrip("*.").strip(".")


def _blocked_match(host: str, blocked: set[str]) -> str:
    """Return the block-list entry that matches host (itself or a subdomain), else ""."""
    host = host.lower().rstrip(".")
    for d in blocked:
        if host == d or host.endswith("." + d):
            return d
    return ""


def _ip_is_public(addr: str) -> bool:
    """True only for a globally routable unicast address."""
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])  # drop an IPv6 zone id
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
            or ip.is_reserved or ip.is_unspecified):
        return False
    # is_global also rules out shared/CGNAT space (100.64.0.0/10) and the like.
    return ip.is_global


class _Guard:
    """The one policy every request passes: scheme, block list, public addresses only."""

    def __init__(self, blocked: set[str], allow_private: bool):
        self.blocked = blocked
        self.allow_private = allow_private

    def check_name(self, url: str) -> tuple[str, int]:
        """Checks that need no DNS. Returns (host, port). Raises _Refused."""
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
            port = parts.port
        except ValueError:
            raise _Refused("invalid url", blocked=False)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https"):
            raise _Refused(f"unsupported scheme: {scheme or '(none)'}", blocked=False)
        if not host:
            raise _Refused("no host in url", blocked=False)
        match = _blocked_match(host, self.blocked)
        if match:
            raise _Refused(f"blocked domain: {match}", blocked=True)
        if not self.allow_private:
            if host == "localhost" or host.endswith(".localhost"):
                raise _Refused(f"private host refused: {host}", blocked=False)
            # IP literals can be refused before any DNS. Short and hex forms (127.1,
            # 0x7f000001) are read here too: not every system's resolver knows them.
            try:
                ipaddress.ip_address(host.split("%", 1)[0])
                literal = True
            except ValueError:
                literal = False
            if literal and not _ip_is_public(host):
                raise _Refused(f"private host refused: {host}", blocked=False)
            if not literal:
                try:
                    plain = socket.inet_ntoa(socket.inet_aton(host))
                except (OSError, UnicodeError):  # a name, not an address
                    plain = ""
                if plain and not _ip_is_public(plain):
                    raise _Refused(f"private host refused: {host} resolves to {plain}", blocked=False)
        return host, port or (443 if scheme == "https" else 80)

    def resolve(self, host: str, port: int) -> list[str]:
        """Resolve host and refuse unless EVERY address is public.

        Raises socket.gaierror when the name does not resolve, _Refused otherwise.
        """
        infos = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_STREAM)
        addrs = list(dict.fromkeys(info[4][0] for info in infos))
        if not addrs:
            raise socket.gaierror(socket.EAI_NONAME, "no addresses")
        if not self.allow_private:
            bad = [a for a in addrs if not _ip_is_public(a)]
            if bad:
                raise _Refused(f"private host refused: {host} resolves to {bad[0]}", blocked=False)
        return addrs

    def check_full(self, url: str) -> None:
        """Name checks plus resolution. For requests we cannot pin (the browser)."""
        host, port = self.check_name(url)
        self.resolve(host, port)


class _PinnedBackend(httpcore.SyncBackend):
    """Resolve, check, and connect to the checked address, in one step.

    Connecting to the address we checked (rather than letting the socket layer
    resolve again) closes the DNS-rebinding race. TLS still uses the original
    hostname for SNI and certificate checks, because httpcore passes it to
    start_tls separately.
    """

    def __init__(self, guard: _Guard):
        self.guard = guard

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            addrs = self.guard.resolve(host, port)
        except socket.gaierror as exc:
            # Same shape httpcore gives a DNS failure, so the caller classifies it once.
            raise httpcore.ConnectError(str(exc)) from exc
        last: Exception | None = None
        for addr in addrs:
            try:
                return super().connect_tcp(addr, port, timeout=timeout, local_address=local_address,
                                           socket_options=socket_options)
            except httpcore.ConnectError as exc:
                last = exc
        raise last or httpcore.ConnectError("no address connected")


def _make_client(guard: _Guard, timeout: float) -> httpx.Client:
    transport = httpx.HTTPTransport()
    # httpcore 1.x keeps its backend here; there is no public setter.
    transport._pool._network_backend = _PinnedBackend(guard)

    def hook(request: httpx.Request) -> None:
        # Every redirect hop: scheme and block list. Addresses are checked at connect.
        guard.check_name(str(request.url))

    return httpx.Client(
        transport=transport,
        follow_redirects=True,
        timeout=timeout,
        headers=HEADERS,
        event_hooks={"request": [hook]},
        trust_env=False,  # no env proxies: the connect check must see the real target
    )


# --- Small helpers -------------------------------------------------------------

def _clean_markdown(text: str) -> str:
    if not text:
        return ""
    lines = [l for l in text.split("\n") if not l.startswith("$time=")]
    return "\n".join(lines).strip()


# Cookie and consent text. Extraction usually drops the banner, but a page
# rendered in a browser can come back as one line of copy and five paragraphs
# about cookies, which then looks like a full page. Measured on a real list:
# one of 25 homepages (2026-11-23).
_COOKIE = re.compile(r"\bcookies?\b", re.IGNORECASE)
_CONSENT_START = re.compile(
    r"^\W*(?:we use cookies|we and our partners use|this (?:web)?site uses cookies|our (?:web)?site uses cookies"
    r"|these cookies|this cookie|by clicking .{0,40}(?:accept|agree))", re.IGNORECASE)
_CONSENT_CONTEXT = re.compile(
    r"consent|accept|preferences|necessary|browser|tracking|analy[sz]|advertis|privacy|opt[ -]?out"
    r"|switch(?:ed)? off|third[- ]part|personal (?:data|information)|marketing efforts", re.IGNORECASE)
_CONSENT_CONTROL = re.compile(
    r"^\W*(?:#+\s*)?(?:accept all|reject all|allow all|deny all|decline all|accept|reject|decline|got it"
    r"|manage (?:preferences|settings|cookies)|cookie (?:settings|preferences|policy|list)|save (?:preferences|settings)"
    r"|confirm my choices|necessary only|[\w ]{0,30} cookies)\W*$", re.IGNORECASE)
_CONSENT_MAX_LINE = 1000  # a consent paragraph is short; a long line is page copy that mentions cookies


def _is_consent(line: str) -> bool:
    text = line.strip()
    if not text or len(text) > _CONSENT_MAX_LINE:
        return False
    if _CONSENT_CONTROL.match(text):
        return True
    cookies = len(_COOKIE.findall(text))
    if not cookies:
        return False
    # One mention of cookies next to "privacy" is often a product line (a consent
    # vendor's homepage), so that alone is not enough.
    return bool(_CONSENT_START.match(text)) or (cookies >= 2 and bool(_CONSENT_CONTEXT.search(text)))


def strip_consent(markdown: str) -> str:
    """The text without cookie banners, consent notices, and their buttons."""
    if not markdown or not _COOKIE.search(markdown) and "accept" not in markdown.lower():
        return markdown
    kept = [line for line in markdown.split("\n") if not _is_consent(line)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def is_thin(markdown: str) -> bool:
    """Too little readable text: fewer than five non-empty lines, or under 200 characters.
    Callers strip consent text first, so a cookie banner never counts as content."""
    text_lines = [l for l in markdown.split("\n") if l.strip() and not l.strip().startswith("![](")]
    return len(text_lines) < 5 or len(markdown) < 200


# trafilatura parses with one module-level lxml HTMLParser, and lxml parsers must not be
# shared between threads: two rows parsing at once crashed the whole process (a double
# free inside lxml, 2026-12-19). Downloads stay parallel; only the parse takes turns.
_EXTRACT_LOCK = threading.Lock()


def _extract(html: str | bytes) -> str:
    """Main-content extraction: the step that strips consent overlays and page furniture."""
    import trafilatura

    try:
        with _EXTRACT_LOCK:
            out = trafilatura.extract(html, output_format="markdown", include_links=False, include_tables=True)
    except Exception:
        return ""
    return _clean_markdown(out or "")


def _is_html(content_type: str) -> bool:
    ct = content_type.split(";")[0].strip().lower()
    # A missing header is common on small sites; let trafilatura decide.
    return ct in ("", "text/html", "application/xhtml+xml")


_PERMANENT_GAI = {
    getattr(socket, name) for name in ("EAI_NONAME", "EAI_NODATA") if hasattr(socket, name)
}


def _is_dns_failure(exc: BaseException) -> bool:
    """True when the error chain holds a 'name does not resolve' failure (not a transient one)."""
    seen = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, socket.gaierror):
            return cur.errno in _PERMANENT_GAI
        cur = cur.__cause__ or cur.__context__
    # Some stacks only keep the message.
    msg = str(exc).lower()
    return "name or service not known" in msg or "nodename nor servname" in msg


def _int_cfg(cfg: dict, key: str, default: int) -> int:
    v = cfg.get(key, default)
    if v is None or v == "":
        return default
    return int(float(v))


def _float_cfg(cfg: dict, key: str, default: float) -> float:
    v = cfg.get(key, default)
    if v is None or v == "":
        return default
    return float(v)


def _env(ctx: Context | None, name: str, default: str = "") -> str:
    if ctx is not None and ctx.env and name in ctx.env:
        return str(ctx.env[name])
    return os.environ.get(name, default)


def _scrubber(ctx: Context | None):
    scrub = getattr(ctx, "scrub", None)
    return scrub if callable(scrub) else (lambda s: s)


# --- Static fetch --------------------------------------------------------------

class _Page:
    """What one static download produced."""

    def __init__(self, status: int, final_url: str, content_type: str, text: str, is_html: bool,
                 html: str | bytes = ""):
        self.status = status
        self.final_url = final_url
        self.content_type = content_type
        self.text = text
        self.is_html = is_html
        self.html = html


def _download(client: httpx.Client, url: str) -> _Page:
    """GET with a 3 MB cap. Raises httpx errors and _Refused; the caller classifies them."""
    with client.stream("GET", url) as resp:
        ct = resp.headers.get("content-type", "")
        final_url = str(resp.url)
        if resp.status_code >= 400 or not _is_html(ct):
            return _Page(resp.status_code, final_url, ct, "", _is_html(ct))
        buf = bytearray()
        for chunk in resp.iter_bytes():
            buf.extend(chunk)
            if len(buf) >= MAX_DOWNLOAD_BYTES:
                del buf[MAX_DOWNLOAD_BYTES:]
                break
        # Decode with the declared charset when there is one; otherwise hand
        # trafilatura the bytes and let it detect the encoding.
        body: str | bytes = bytes(buf)
        if resp.charset_encoding:
            try:
                body = bytes(buf).decode(resp.charset_encoding, errors="replace")
            except LookupError:
                pass
        return _Page(resp.status_code, final_url, ct, _extract(body), True, body)


# --- Headings and links, for extract = "headings" and follow ---------------------

class _Outline(HTMLParser):
    """The title, H1s, H2s, and links of one HTML page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.h1, self.h2, self.links = "", [], [], []
        self._in: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("title", "h1", "h2") and self._in is None:
            self._in, self._buf = tag, []
        elif tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)

    def handle_endtag(self, tag):
        if tag == self._in:
            text = " ".join("".join(self._buf).split())
            if tag == "title" and not self.title:
                self.title = text
            elif tag == "h1" and text:
                self.h1.append(text)
            elif tag == "h2" and text:
                self.h2.append(text)
            self._in = None

    def handle_data(self, data):
        if self._in is not None:
            self._buf.append(data)


def outline(html: str | bytes) -> _Outline:
    parser = _Outline()
    try:
        parser.feed(html.decode("utf-8", errors="replace") if isinstance(html, bytes) else html)
    except Exception:
        pass  # a broken page still gives what was read before it broke
    return parser


def headings_line(url: str, page: _Outline) -> str:
    return (f"URL: {url} | Title: {page.title} | H1: {' / '.join(page.h1)} | "
            f"H2s: {' | '.join(page.h2[:12])}")


_SKIP_LINK = re.compile(r"\.(?:pdf|jpe?g|png|gif|svg|webp|zip|docx?|xlsx?|mp4|mp3)$|^/(?:wp-|cdn-cgi|feed)", re.IGNORECASE)


def same_site_links(base_url: str, links: list[str], wanted: int) -> list[str]:
    """Up to `wanted` distinct pages on the same site, in the order the page links them."""
    base = urlsplit(base_url)
    found: list[str] = []
    for href in links:
        if wanted and len(found) >= wanted:
            break
        absolute = urlsplit(urljoin(base_url, href.strip()))
        if absolute.scheme not in ("http", "https") or absolute.netloc.lower().removeprefix("www.") != base.netloc.lower().removeprefix("www."):
            continue
        path = absolute.path or "/"
        if path in ("", "/") or _SKIP_LINK.search(path) or path.rstrip("/") == base.path.rstrip("/"):
            continue
        clean = urlunsplit((absolute.scheme, absolute.netloc, path, "", ""))
        if clean not in found:
            found.append(clean)
    return found


# --- Escalation ----------------------------------------------------------------
# Each backend returns (markdown, final_url). ("", url) means nothing usable.

def _playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:
        return False
    return True


def _lightpanda_path(ctx: Context | None) -> str:
    path = _env(ctx, "LIGHTPANDA_PATH", "/opt/homebrew/bin/lightpanda")
    return path if path and (os.path.exists(path) or shutil.which(path)) else ""


def _fetch_playwright(url: str, guard: _Guard) -> tuple[str, str]:
    """Render in headless Chromium with every request guarded, then extract.

    One browser per call keeps threads independent. If the page tries to
    navigate its main frame somewhere the guard refuses (a 302 or a JS
    redirect), the whole render is discarded rather than trusting what is left.
    """
    from playwright.sync_api import sync_playwright

    refused_navigation: list[str] = []

    def route(r) -> None:
        req = r.request
        try:
            guard.check_full(req.url)
        except Exception as exc:  # _Refused, or a name that does not resolve
            if req.is_navigation_request() and req.frame.parent_frame is None:
                refused_navigation.append(str(getattr(exc, "reason", exc)))
            r.abort("blockedbyclient")
            return
        r.continue_()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            # Service workers would fetch outside page.route, so they are off.
            context = browser.new_context(user_agent=USER_AGENT, service_workers="block")
            page = context.new_page()
            page.route("**/*", route)
            page.goto(url, timeout=BROWSER_TIMEOUT * 1000, wait_until="domcontentloaded")
            try:
                # Give JS redirects and late content a moment, without waiting forever.
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass
            html = page.content()
            final_url = page.url
        finally:
            browser.close()
    if refused_navigation:
        return "", url
    try:
        guard.check_name(final_url)
    except _Refused:
        return "", url
    return _extract(html), final_url


def _fetch_lightpanda(url: str, binary: str, guard: _Guard) -> tuple[str, str]:
    """Opt-in and UNGUARDED while it runs: Lightpanda follows redirects and runs
    scripts on its own. Afterwards, refuse the result if its final URL fails the guard."""
    proc = subprocess.run(
        [binary, "fetch", "--json", "--dump", "html", url],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=BROWSER_TIMEOUT,
    )
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return "", url
    final_url = str(data.get("url") or "")
    if not final_url:
        return "", url  # cannot tell where it ended up, so do not trust it
    try:
        guard.check_full(final_url)
    except Exception:
        return "", url
    return _extract(str(data.get("content") or "")), final_url


def _escalate(url: str, mode: str, guard: _Guard, ctx: Context | None) -> tuple[str, str, str]:
    """Return (markdown, backend, final_url); ("", "", url) when nothing worked.

    "auto" uses Playwright only. Lightpanda cannot be intercepted, so it never
    runs unless the spec asks for it by name.
    """
    try:
        if mode == "auto" and _playwright_available():
            text, final = _fetch_playwright(url, guard)
            if text:
                return text, "playwright", final
        elif mode == "lightpanda":
            binary = _lightpanda_path(ctx)
            if binary:
                text, final = _fetch_lightpanda(url, binary, guard)
                if text:
                    return text, "lightpanda", final
    except Exception:
        pass  # e.g. browsers not installed, or a subprocess timeout
    return "", "", url


# --- Assembly ------------------------------------------------------------------

def _assemble(pages: list[tuple[str, str]], max_chars: int) -> str:
    """Join (heading, text) pages under a shared budget. The first page has no heading.

    The budget is split fairly: each page gets what is left divided by the pages
    still to come, so a long home page cannot starve /about and a short one
    leaves its unused share to the rest.
    """
    out: list[str] = []
    used = 0
    for i, (heading, text) in enumerate(pages):
        sep = "\n\n" if out else ""
        head = f"## {heading}\n\n" if heading else ""
        remaining = max_chars - used - len(sep) - len(head)
        if remaining <= 0:
            break
        share = remaining // (len(pages) - i)
        if i == len(pages) - 1:
            share = remaining
        body = text[:max(share, 0)].rstrip()
        if not body:
            continue
        piece = sep + head + body
        out.append(piece)
        used += len(piece)
    return "".join(out)[:max_chars]


# --- Contract ------------------------------------------------------------------

def _is_template(v) -> bool:
    return isinstance(v, str) and "{{" in v


def validate(cfg: dict, ctx: Context) -> list[str]:
    problems: list[str] = []
    url = cfg.get("url")
    if not isinstance(url, str) or not url.strip():
        problems.append("url is required (a string, e.g. \"{{website}}\")")

    for key, lo, hi in (("max_chars", 1, 200_000), ("timeout", 1, 300)):
        if key not in cfg or _is_template(cfg[key]):
            continue
        v = cfg[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            problems.append(f"{key} must be a number")
        elif not lo <= v <= hi:
            problems.append(f"{key} must be between {lo} and {hi}")

    esc = cfg.get("escalate", "auto")
    if not _is_template(esc) and esc not in ESCALATE_VALUES:
        problems.append(f"escalate must be one of {', '.join(ESCALATE_VALUES)}")

    if cfg.get("extract", "text") not in ("text", "headings"):
        problems.append('extract must be "text" or "headings"')
    follow = cfg.get("follow", 0)
    if not isinstance(follow, int) or isinstance(follow, bool) or not 0 <= follow <= 10:
        problems.append("follow must be a whole number from 0 to 10")
    paths = cfg.get("paths")
    if paths is not None:
        if not isinstance(paths, list):
            problems.append("paths must be a list of strings starting with /")
        else:
            for p in paths:
                if not isinstance(p, str) or not (p.startswith("/") or _is_template(p)):
                    problems.append(f"paths entry must be a string starting with /: {p!r}")

    blocked = cfg.get("blocked_domains")
    if blocked is not None and (not isinstance(blocked, list) or not all(isinstance(d, str) for d in blocked)):
        problems.append("blocked_domains must be a list of strings")

    unknown = sorted(set(cfg) - KNOWN_KEYS - RESERVED_KEYS)
    if unknown:
        problems.append(f"unknown key(s) for fetch: {', '.join(unknown)}")
    return problems


def estimate(cfg: dict, n_rows: int, ctx: Context) -> float:
    return 0.0


def run(cfg: dict, ctx: Context) -> Result:
    started = time.monotonic()
    scrub = _scrubber(ctx)
    try:
        return _run(cfg, ctx, started, scrub)
    except Exception as exc:  # the contract: never raise
        return Result.fail(scrub(f"fetch crashed: {type(exc).__name__}: {exc}"), retryable=True,
                           meta={"elapsed_ms": _ms(started)})


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _run(cfg: dict, ctx: Context, started: float, scrub) -> Result:
    url = normalize_url(str(cfg.get("url") or ""))
    if not url:
        return Result.skipped("empty url")
    safe_url = scrub(url)  # the rendered URL can carry a secret (?api_key={{env.KEY}})

    try:
        max_chars = _int_cfg(cfg, "max_chars", DEFAULT_MAX_CHARS)
        timeout = _float_cfg(cfg, "timeout", DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        return Result.fail("max_chars and timeout must be numbers", retryable=False)
    escalate = str(cfg.get("escalate") or "auto").strip().lower()
    paths = [p for p in (cfg.get("paths") or []) if isinstance(p, str) and p.strip()]

    blocked = {_normalize_domain(d) for d in DEFAULT_BLOCKED}
    blocked |= {_normalize_domain(d) for d in (cfg.get("blocked_domains") or []) if isinstance(d, str)}
    blocked.discard("")
    guard = _Guard(blocked, allow_private=_env(ctx, "LISTMASON_ALLOW_PRIVATE_HOSTS") == "1")

    def meta(**kw) -> dict:
        return {"elapsed_ms": _ms(started), **kw}

    def refused(r: _Refused, source: str) -> Result:
        reason = scrub(r.reason)
        if r.blocked:
            return Result.skipped(reason, source=source)
        return Result.fail(reason, retryable=False, source=source, meta=meta())

    try:
        guard.check_name(url)  # no DNS yet: a blocked domain costs nothing
    except _Refused as r:
        return refused(r, safe_url)

    with _make_client(guard, timeout) as client:
        try:
            home = _download(client, url)
        except _Refused as r:  # a hop, or the address, failed the guard
            return refused(r, safe_url)
        except httpx.TimeoutException as exc:
            return Result.fail(f"timeout: {type(exc).__name__}", retryable=True, source=safe_url, meta=meta())
        except httpx.TooManyRedirects:
            return Result.fail("too many redirects", retryable=False, source=safe_url, meta=meta())
        except httpx.ConnectError as exc:
            if _is_dns_failure(exc):
                host = scrub(urlsplit(url).hostname or "")
                return Result.fail(f"dns: domain does not resolve: {host}",
                                   retryable=False, source=safe_url, meta=meta())
            return Result.fail(scrub(f"connect error: {exc}"), retryable=True, source=safe_url, meta=meta())
        except httpx.HTTPError as exc:
            return Result.fail(scrub(f"http error: {type(exc).__name__}: {exc}"), retryable=True,
                               source=safe_url, meta=meta())

        source = home.final_url
        status = home.status
        if status in (404, 410):
            return Result.empty(source=scrub(source), meta=meta(status=status, backend="static", chars=0, thin=True))
        if status in (403, 429) or status >= 500:
            return Result.fail(f"http {status}", retryable=True, source=scrub(source), meta=meta(status=status))
        if status >= 400:
            # 400, 401, 451 and the like: the same request will fail the same way.
            return Result.fail(f"http {status}", retryable=False, source=scrub(source), meta=meta(status=status))
        if not home.is_html:
            return Result.empty(source=scrub(source), meta=meta(
                status=status, backend="static", chars=0, thin=True, content_type=scrub(home.content_type)))

        home_text, backend = strip_consent(home.text), "static"
        if is_thin(home_text) and escalate in ("auto", "lightpanda"):
            esc_text, esc_backend, esc_final = _escalate(source, escalate, guard, ctx)
            esc_text = strip_consent(esc_text)
            if len(esc_text) > len(home_text):
                home_text, backend, source = esc_text, esc_backend, esc_final

        pages: list[tuple[str, str]] = [("", scrub(home_text))]
        home_outline = outline(home.html)
        outlines: list[tuple[str, _Outline]] = [(source, home_outline)]
        parts = urlsplit(source)
        extras = [urlunsplit((parts.scheme, parts.netloc, path, "", "")) for path in paths]
        follow = cfg.get("follow", 0) if isinstance(cfg.get("follow", 0), int) else 0
        if follow:
            extras += [u for u in same_site_links(source, home_outline.links, follow) if u not in extras]
        for extra in extras:
            try:
                guard.check_name(extra)
                page = _download(client, extra)
            except Exception:
                continue  # an extra page is best-effort
            page_text = strip_consent(page.text) if page.text else ""
            if page.status < 400 and page.is_html and page_text:
                pages.append((urlsplit(page.final_url).path or extra, scrub(page_text)))
                outlines.append((page.final_url, outline(page.html)))

    if cfg.get("extract") == "headings":
        text = scrub(" ||| ".join(headings_line(url, o) for url, o in outlines))[:max_chars]
        m = meta(status=status, backend="static", chars=len(text), pages=len(outlines),
                 thin=not any(o.title or o.h1 for _, o in outlines))
        return Result.ok(text, source=scrub(source), meta=m) if text.strip() else Result.empty(source=scrub(source), meta=m)

    text = _assemble(pages, max_chars)
    m = meta(status=status, backend=backend, chars=len(text), thin=is_thin(text))
    if not text.strip():
        return Result.empty(source=scrub(source), meta=m)
    return Result.ok(text, source=scrub(source), meta=m)
