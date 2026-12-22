"""Tests for the fetch column type. Local http.server only; no public internet."""

from __future__ import annotations

import os
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from listmason.columns import fetch
from listmason.columns.base import EMPTY, ERROR, OK, SKIPPED, Context

ARTICLE_BODY = "\n".join(
    f"<p>Paragraph {i}: Acme Robotics builds autonomous forklifts for mid-sized warehouses "
    f"and sells them to operations leaders who need to move more pallets per shift.</p>"
    for i in range(12)
)

ARTICLE = f"""<!DOCTYPE html>
<html><head><title>Acme Robotics</title></head>
<body>
<nav><a href="/">Home</a> <a href="/products">NAVLINKTEXT Products</a> <a href="/careers">Careers</a></nav>
<div id="cookie-banner" class="cookie-consent">
  <p>COOKIEBANNERTEXT We use cookies to improve your experience. Accept all cookies?</p>
  <button>Accept</button>
</div>
<main><article>
<h1>Autonomous forklifts for real warehouses</h1>
{ARTICLE_BODY}
</article></main>
<footer><p>FOOTERTEXT Copyright 2026 Acme Robotics. All rights reserved. Privacy policy.</p></footer>
</body></html>"""

ABOUT = """<!DOCTYPE html><html><body><main><article>
<h1>About us</h1>
""" + "\n".join(f"<p>About paragraph {i}: ABOUTMARKER the team was founded by warehouse operators "
                f"who were tired of slow, unsafe pallet moves on night shifts.</p>" for i in range(6)) + """
</article></main></body></html>"""

JS_REDIRECT_PAGE = """<!DOCTYPE html><html><body><p>Loading.</p>
<script>location.href = "{target}";</script></body></html>"""

THIN = "<!DOCTYPE html><html><body><main><p>Coming soon.</p></main></body></html>"


class Handler(BaseHTTPRequestHandler):
    hits: list[str] = []
    js_target = ""

    def log_message(self, *args):  # keep test output clean
        pass

    def _send(self, status: int, body: bytes, ctype: str = "text/html; charset=utf-8", extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        Handler.hits.append(self.path)
        p = self.path
        if p in ("/", "/article"):
            self._send(200, ARTICLE.encode())
        elif p == "/about":
            self._send(200, ABOUT.encode())
        elif p == "/thin":
            self._send(200, THIN.encode())
        elif p == "/blank":
            self._send(200, b"<html><body></body></html>")
        elif p == "/gone":
            self._send(404, b"<html><body>Not found</body></html>")
        elif p == "/boom":
            self._send(500, b"<html><body>Server error</body></html>")
        elif p == "/doc.pdf":
            self._send(200, b"%PDF-1.4 fake", ctype="application/pdf")
        elif p == "/to-short-loopback":
            port = self.server.server_address[1]
            self._send(302, b"", extra={"Location": f"http://127.2:{port}/article"})
        elif p == "/js-redirect":
            self._send(200, JS_REDIRECT_PAGE.format(target=Handler.js_target).encode())
        elif p == "/to-linkedin":
            self._send(302, b"", extra={"Location": "https://www.linkedin.com/company/acme"})
        elif p == "/old":
            self._send(301, b"", extra={"Location": "/article"})
        else:
            self._send(404, b"nope")


class LandingHandler(BaseHTTPRequestHandler):
    hits: list[str] = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        LandingHandler.hits.append(self.path)
        body = ARTICLE.replace("Autonomous forklifts", "LANDINGMARKER Autonomous forklifts").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _no_private_env() -> dict:
    return {k: v for k, v in os.environ.items() if k != "LISTMASON_ALLOW_PRIVATE_HOSTS"}


class FetchServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env = mock.patch.dict(os.environ, {"LISTMASON_ALLOW_PRIVATE_HOSTS": "1"})
        cls._env.start()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls._env.stop()

    def setUp(self):
        Handler.hits.clear()
        self.ctx = Context(env={"LISTMASON_ALLOW_PRIVATE_HOSTS": "1"})

    def run_fetch(self, **cfg):
        cfg.setdefault("escalate", "none")
        return fetch.run(cfg, self.ctx)

    def test_article_extracts_main_text_and_drops_furniture(self):
        r = self.run_fetch(url=self.base + "/article")
        self.assertEqual(r.status, OK, r.error)
        self.assertIn("autonomous forklifts", r.value.lower())
        self.assertIn("Paragraph 3", r.value)
        for junk in ("NAVLINKTEXT", "COOKIEBANNERTEXT", "FOOTERTEXT"):
            self.assertNotIn(junk, r.value)
        self.assertEqual(r.meta["status"], 200)
        self.assertEqual(r.meta["backend"], "static")
        self.assertEqual(r.meta["chars"], len(r.value))
        self.assertFalse(r.meta["thin"])
        self.assertIn("elapsed_ms", r.meta)
        self.assertEqual(r.cost_usd, 0.0)

    def test_max_chars_cap(self):
        r = self.run_fetch(url=self.base + "/article", max_chars=250)
        self.assertEqual(r.status, OK)
        self.assertLessEqual(len(r.value), 250)
        self.assertEqual(r.meta["chars"], len(r.value))

    def test_404_is_empty_with_status(self):
        r = self.run_fetch(url=self.base + "/gone")
        self.assertEqual(r.status, EMPTY)
        self.assertEqual(r.meta["status"], 404)

    def test_500_is_retryable_error(self):
        r = self.run_fetch(url=self.base + "/boom")
        self.assertEqual(r.status, ERROR)
        self.assertTrue(r.retryable)
        self.assertEqual(r.meta["status"], 500)

    def test_pdf_is_empty_with_content_type(self):
        r = self.run_fetch(url=self.base + "/doc.pdf")
        self.assertEqual(r.status, EMPTY)
        self.assertIn("application/pdf", r.meta["content_type"])

    def test_paths_appended_under_headings(self):
        r = self.run_fetch(url=self.base + "/", paths=["/about", "/missing"], max_chars=3000)
        self.assertEqual(r.status, OK, r.error)
        self.assertTrue(r.value.startswith("# Autonomous") or "Paragraph 0" in r.value.split("## /about")[0])
        self.assertIn("## /about", r.value)
        self.assertIn("ABOUTMARKER", r.value.split("## /about", 1)[1])
        self.assertNotIn("## /missing", r.value)  # failed extra path dropped silently
        self.assertLessEqual(len(r.value), 3000)
        self.assertEqual(Handler.hits, ["/", "/about", "/missing"])

    def test_headings_give_each_page_its_title_and_headings(self):
        r = self.run_fetch(url=self.base + "/", paths=["/about"], extract="headings")
        self.assertEqual(r.status, OK, r.error)
        home, about = r.value.split(" ||| ")
        self.assertTrue(home.startswith(f"URL: {self.base}/ | Title: Acme Robotics | H1: Autonomous forklifts"))
        self.assertIn("| H1: About us |", about)
        self.assertEqual(r.meta["pages"], 2)

    def test_follow_reads_pages_the_homepage_links_to(self):
        r = self.run_fetch(url=self.base + "/", extract="headings", follow=2)
        self.assertEqual(Handler.hits, ["/", "/products", "/careers"])
        self.assertEqual(r.meta["pages"], 1)  # both links are 404 on the test site, so only the homepage

    def test_extract_and_follow_are_validated(self):
        self.assertTrue(fetch.validate({"url": "x", "extract": "html"}, Context()))
        self.assertTrue(fetch.validate({"url": "x", "follow": 99}, Context()))
        self.assertEqual(fetch.validate({"url": "x", "extract": "headings", "follow": 3}, Context()), [])

    def test_same_site_links(self):
        links = ["/", "/a", "https://other.com/b", "/a#top", "/file.pdf", "mailto:x@y.z", "https://www.acme.com/c", "/d"]
        self.assertEqual(fetch.same_site_links("https://acme.com/", links, 3),
                         ["https://acme.com/a", "https://www.acme.com/c", "https://acme.com/d"])

    def test_paths_share_budget(self):
        r = self.run_fetch(url=self.base + "/", paths=["/about"], max_chars=600)
        self.assertLessEqual(len(r.value), 600)
        self.assertIn("## /about", r.value)  # a long home page does not starve the extra path

    def test_thin_page_without_escalation(self):
        with mock.patch.object(fetch, "_escalate") as esc:
            r = self.run_fetch(url=self.base + "/thin")
            esc.assert_not_called()
        self.assertIn(r.status, (OK, EMPTY))
        self.assertTrue(r.meta["thin"])
        if r.status == OK:
            self.assertIn("Coming soon", r.value)

    def test_blank_page_is_empty(self):
        r = self.run_fetch(url=self.base + "/blank")
        self.assertEqual(r.status, EMPTY)

    def test_thin_page_escalates_on_auto(self):
        long_text = "\n".join(f"Rendered line {i} with enough words to count as text." for i in range(10))
        final = self.base + "/rendered"
        with mock.patch.object(fetch, "_escalate", return_value=(long_text, "playwright", final)) as esc:
            r = self.run_fetch(url=self.base + "/thin", escalate="auto")
            esc.assert_called_once()
        self.assertEqual(r.meta["backend"], "playwright")
        self.assertEqual(r.source, final)  # source follows the browser's final URL
        self.assertIn("Rendered line 3", r.value)

    def test_redirect_recorded_in_source(self):
        r = self.run_fetch(url=self.base + "/old")
        self.assertEqual(r.status, OK, r.error)
        self.assertEqual(r.source, self.base + "/article")

    def test_redirect_into_blocked_domain_is_refused(self):
        # The request hook checks every hop, so the LinkedIn request is never sent.
        r = self.run_fetch(url=self.base + "/to-linkedin")
        self.assertEqual(r.status, SKIPPED)
        self.assertIn("blocked domain: linkedin.com", r.error)

    # --- Hole 1: names and non-canonical literals that resolve to private addresses

    def test_short_and_hex_loopback_refused(self):
        port = self.server.server_address[1]
        hosts = ["127.1", "0x7f.0.0.1", "0x7f000001", "2130706433"]
        local = socket.gethostname()
        if local.endswith(".local"):
            hosts.append(local)  # the Mac's own mDNS name resolves to its private addresses
        with mock.patch.dict(os.environ, _no_private_env(), clear=True):
            for host in hosts:
                r = fetch.run({"url": f"http://{host}:{port}/article", "escalate": "none"}, Context())
                self.assertEqual(r.status, ERROR, host)
                self.assertFalse(r.retryable, host)
                self.assertIn("private host refused", r.error, host)
        self.assertEqual(Handler.hits, [])  # nothing ever reached the server

    def test_redirect_to_short_form_loopback_refused(self):
        # Treat the server's own address as public, so only the redirect hop is under test.
        real = fetch._ip_is_public
        with mock.patch.dict(os.environ, _no_private_env(), clear=True), \
                mock.patch.object(fetch, "_ip_is_public", side_effect=lambda a: a == "127.0.0.1" or real(a)):
            r = fetch.run({"url": self.base + "/to-short-loopback", "escalate": "none"}, Context())
        self.assertEqual(r.status, ERROR)
        self.assertFalse(r.retryable)
        self.assertIn("127.0.0.2", r.error)  # 127.2 was normalised by the resolver, then refused
        self.assertEqual(Handler.hits, ["/to-short-loopback"])

    def test_secret_scrubbed_from_source_and_error(self):
        ctx = Context(env={"LISTMASON_ALLOW_PRIVATE_HOSTS": "1"}, secrets=("SECRETKEY123",))
        r = fetch.run({"url": self.base + "/gone?api_key=SECRETKEY123", "escalate": "none"}, ctx)
        self.assertNotIn("SECRETKEY123", r.source)
        self.assertIn("***", r.source)
        with mock.patch.object(fetch, "_download", side_effect=fetch.httpx.ConnectError("refused SECRETKEY123")):
            r = fetch.run({"url": self.base + "/?k=SECRETKEY123"}, ctx)
        self.assertNotIn("SECRETKEY123", r.error + r.source)

    def test_empty_url_skipped(self):
        r = self.run_fetch(url="   ")
        self.assertEqual(r.status, SKIPPED)
        self.assertEqual(r.error, "empty url")


def _browser_ready() -> bool:
    """Playwright installed is not enough: its Chromium has to be installed too (`playwright install chromium`)."""
    if not fetch._playwright_available():
        return False
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


@unittest.skipUnless(_browser_ready(), "Playwright or its Chromium browser is not installed")
class PlaywrightGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env = mock.patch.dict(os.environ, {"LISTMASON_ALLOW_PRIVATE_HOSTS": "1"})
        cls._env.start()
        cls.site = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.landing = ThreadingHTTPServer(("127.0.0.1", 0), LandingHandler)
        for srv in (cls.site, cls.landing):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.site.server_address[1]}"
        cls.landing_url = f"http://localhost:{cls.landing.server_address[1]}/landing"

    @classmethod
    def tearDownClass(cls):
        for srv in (cls.site, cls.landing):
            srv.shutdown()
            srv.server_close()
        cls._env.stop()

    def setUp(self):
        Handler.hits.clear()
        LandingHandler.hits.clear()
        Handler.js_target = self.landing_url
        self.ctx = Context(env={"LISTMASON_ALLOW_PRIVATE_HOSTS": "1"})

    def test_js_redirect_to_refused_host_is_aborted(self):
        r = fetch.run({"url": self.base + "/js-redirect", "escalate": "auto",
                       "blocked_domains": ["localhost"]}, self.ctx)
        self.assertEqual(LandingHandler.hits, [])  # the browser never reached the second port
        self.assertNotEqual(r.meta.get("backend"), "playwright")  # the render was discarded
        self.assertNotIn("LANDINGMARKER", r.value)
        self.assertEqual(r.source, self.base + "/js-redirect")

    def test_js_redirect_allowed_sets_final_source(self):
        # Control: without the block, the same page really does redirect, and source follows it.
        r = fetch.run({"url": self.base + "/js-redirect", "escalate": "auto"}, self.ctx)
        self.assertTrue(LandingHandler.hits)
        self.assertEqual(r.meta["backend"], "playwright")
        self.assertIn("LANDINGMARKER", r.value)
        self.assertEqual(r.source, self.landing_url)


class FetchOfflineTests(unittest.TestCase):
    def test_normalize_url(self):
        n = fetch.normalize_url
        self.assertEqual(n("acme.com"), "https://acme.com")
        self.assertEqual(n("  www.acme.com/about "), "https://www.acme.com/about")
        self.assertEqual(n("http://acme.com"), "http://acme.com")
        self.assertEqual(n("https://acme.com/x?y=1"), "https://acme.com/x?y=1")
        self.assertEqual(n("//acme.com"), "https://acme.com")
        self.assertEqual(n(""), "")

    def test_blocked_domain_skipped_without_request(self):
        with mock.patch.object(fetch.httpx, "Client", side_effect=AssertionError("no request allowed")):
            for url in ("linkedin.com/in/someone", "https://www.linkedin.com/company/x",
                        "uk.linkedin.com", "x.com/acme", "m.facebook.com"):
                r = fetch.run({"url": url}, Context())
                self.assertEqual(r.status, SKIPPED, url)
                self.assertTrue(r.error.startswith("blocked domain:"), r.error)
            r = fetch.run({"url": "shop.example.org", "blocked_domains": ["example.org"]}, Context())
            self.assertEqual(r.status, SKIPPED)
        # Not a subdomain match: "notx.com" must not be blocked by "x.com".
        self.assertEqual(fetch._blocked_match("notx.com", {"x.com"}), "")

    def test_private_host_refused_without_env(self):
        env = {k: v for k, v in os.environ.items() if k != "LISTMASON_ALLOW_PRIVATE_HOSTS"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(fetch.httpx, "Client", side_effect=AssertionError("no request allowed")):
            for url in ("http://127.0.0.1:8000/", "http://localhost/", "http://10.0.0.5/",
                        "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data",
                        "http://[::1]/", "http://100.64.0.1/", "http://[::ffff:127.0.0.1]/",
                        "ftp://acme.com/"):
                r = fetch.run({"url": url}, Context())
                self.assertEqual(r.status, ERROR, url)
                self.assertFalse(r.retryable, url)

    def test_public_name_resolving_private_is_refused(self):
        def fake_gai(host, port, *a, **k):
            table = {"acme-public.example": ["127.0.0.1"],
                     "mixed.example": ["93.184.215.14", "10.1.2.3"],
                     "cgnat.example": ["100.64.1.1"],
                     "mapped.example": ["::ffff:192.168.0.1"]}
            return [(socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port))
                    for a in table[host]]
        with mock.patch.dict(os.environ, _no_private_env(), clear=True), \
                mock.patch.object(fetch.socket, "getaddrinfo", side_effect=fake_gai):
            for host in ("acme-public.example", "mixed.example", "cgnat.example", "mapped.example"):
                r = fetch.run({"url": host, "escalate": "none"}, Context())
                self.assertEqual(r.status, ERROR, host)
                self.assertFalse(r.retryable, host)
                self.assertIn("private host refused", r.error, host)
            # The browser path's check uses the same resolver.
            guard = fetch._Guard(set(), allow_private=False)
            with self.assertRaises(fetch._Refused):
                guard.check_full("https://acme-public.example/")

    def test_guard_accepts_all_public(self):
        guard = fetch._Guard(set(), allow_private=False)
        gai = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 443))]
        with mock.patch.object(fetch.socket, "getaddrinfo", return_value=gai):
            self.assertEqual(guard.resolve("example.com", 443), ["93.184.215.14"])

    def test_lightpanda_never_chosen_by_auto(self):
        guard = fetch._Guard(set(), allow_private=True)
        with mock.patch.object(fetch, "_playwright_available", return_value=False), \
                mock.patch.object(fetch, "_lightpanda_path", return_value="/bin/true"), \
                mock.patch.object(fetch, "_fetch_lightpanda", return_value=("text " * 100, "https://a.test/")) as lp:
            self.assertEqual(fetch._escalate("https://a.test/", "auto", guard, Context()), ("", "", "https://a.test/"))
            lp.assert_not_called()
            text, backend, final = fetch._escalate("https://a.test/", "lightpanda", guard, Context())
            lp.assert_called_once()
            self.assertEqual(backend, "lightpanda")
        self.assertIn("UNGUARDED", fetch.DOC)

    def test_lightpanda_result_refused_when_final_url_private_or_blocked(self):
        guard = fetch._Guard({"linkedin.com"}, allow_private=False)
        for final in ("http://127.0.0.1/admin", "https://www.linkedin.com/in/x"):
            out = mock.Mock(stdout=fetch.json.dumps({"url": final, "content": ARTICLE}))
            with mock.patch.object(fetch.subprocess, "run", return_value=out):
                self.assertEqual(fetch._fetch_lightpanda("https://a.test/", "/bin/true", guard),
                                 ("", "https://a.test/"), final)

    def test_dns_failure_classified_permanent(self):
        gai = socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided, or not known")
        try:
            try:
                raise gai
            except socket.gaierror as e:
                raise fetch.httpx.ConnectError("boom") from e
        except fetch.httpx.ConnectError as exc:
            self.assertTrue(fetch._is_dns_failure(exc))
        transient = fetch.httpx.ConnectError("[Errno 61] Connection refused")
        self.assertFalse(fetch._is_dns_failure(transient))

    def test_dns_failure_result_not_retryable(self):
        def boom(*a, **k):
            raise fetch.httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known")
        with mock.patch.object(fetch, "_download", side_effect=boom):
            r = fetch.run({"url": "no-such-domain.invalid"}, Context())
        self.assertEqual(r.status, ERROR)
        self.assertFalse(r.retryable)

    def test_timeout_is_retryable(self):
        with mock.patch.object(fetch, "_download", side_effect=fetch.httpx.ReadTimeout("slow")):
            r = fetch.run({"url": "acme.com"}, Context())
        self.assertEqual(r.status, ERROR)
        self.assertTrue(r.retryable)

    def test_run_never_raises(self):
        with mock.patch.object(fetch, "_download", side_effect=RuntimeError("unexpected")):
            r = fetch.run({"url": "acme.com"}, Context())
        self.assertEqual(r.status, ERROR)

    def test_validate(self):
        ctx = Context()
        self.assertEqual(fetch.validate({"name": "site", "type": "fetch", "url": "{{website}}"}, ctx), [])
        self.assertEqual(fetch.validate({"url": "{{website}}", "max_chars": 4000, "timeout": 10,
                                         "escalate": "none", "paths": ["/about"],
                                         "blocked_domains": ["crunchbase.com"]}, ctx), [])
        self.assertTrue(fetch.validate({}, ctx))
        self.assertTrue(fetch.validate({"url": "x", "max_chars": 0}, ctx))
        self.assertTrue(fetch.validate({"url": "x", "max_chars": "lots"}, ctx))
        self.assertTrue(fetch.validate({"url": "x", "timeout": -1}, ctx))
        self.assertTrue(fetch.validate({"url": "x", "escalate": "always"}, ctx))
        self.assertTrue(fetch.validate({"url": "x", "paths": "/about"}, ctx))
        self.assertTrue(fetch.validate({"url": "x", "paths": ["about"]}, ctx))
        self.assertTrue(fetch.validate({"url": "x", "urll": "y"}, ctx))

    def test_contract_constants(self):
        self.assertEqual(fetch.TYPE, "fetch")
        self.assertEqual(fetch.DEFAULT_WORKERS, 4)
        self.assertEqual(fetch.estimate({"url": "x"}, 1000, Context()), 0.0)
        self.assertIn("url", fetch.DOC)

    def test_is_thin(self):
        self.assertTrue(fetch.is_thin("one line"))
        self.assertFalse(fetch.is_thin("\n".join(["a line of real readable text here"] * 8)))

    def test_consent_text_is_stripped_and_does_not_count_as_content(self):
        # Shaped like a real homepage: one line of
        # copy, then the consent manager's paragraphs, then its buttons.
        page = "\n\n".join([
            "Book a 15-minute conversation with a customer of ours.",
            "We use cookies to enhance site navigation, analyze site usage, and assist in our marketing efforts.",
            "These cookies are necessary for the website to function and cannot be switched off in our systems.",
            "These cookies allow us to count visits and traffic sources so we can measure the performance of our site.",
            "Targeting Cookies", "Accept All", "Reject All", "Cookie Settings",
        ])
        self.assertFalse(fetch.is_thin(page))
        stripped = fetch.strip_consent(page)
        self.assertEqual(stripped, "Book a 15-minute conversation with a customer of ours.")
        self.assertTrue(fetch.is_thin(stripped))

    def test_copy_that_mentions_cookies_is_kept(self):
        page = "\n\n".join([
            "## Session tracking without third-party scripts",
            "Our SDK replaces session cookies with a signed token, so product teams keep their analytics.",
            "Manage cookie consent and privacy preferences across every site you run.",
            "Pricing starts at 50 seats.",
        ])
        self.assertEqual(fetch.strip_consent(page), page)
        self.assertEqual(fetch.strip_consent("Plain page.\n\nNo banner here."), "Plain page.\n\nNo banner here.")


if __name__ == "__main__":
    unittest.main()
