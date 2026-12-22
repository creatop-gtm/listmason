"""Tests for the http column type, against a local server only."""

from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import httpx

from listmason.columns import http as col
from listmason.columns.base import EMPTY, ERROR, OK, SKIPPED, Context

SECRET = "sk-test-very-secret-123"
CTX_SECRET = "the-secret"
COMPANY = {
    "data": {
        "company": {"employees": 120, "name": "Acme", "public": False, "tags": ["a", "b"], "ceo": None},
        "size": "51-200",
        "industry": "Software",
    },
    "results": [{"name": "first"}, {"name": "second"}],
}

# Per-key hit counters for the flaky endpoints, shared across handler threads.
_hits: dict[str, int] = {}
_hits_lock = threading.Lock()


def _hit(key: str) -> int:
    with _hits_lock:
        _hits[key] = _hits.get(key, 0) + 1
        return _hits[key]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # keep test output clean
        pass

    def _send(self, status: int, body, ctype: str = "application/json", headers: dict | None = None) -> None:
        raw = (json.dumps(body) if ctype == "application/json" else body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client timed out and hung up, as /slow intends

    def _route(self) -> None:
        parts = urlsplit(self.path)
        path, query = parts.path, parse_qs(parts.query)
        key = query.get("k", [""])[0]
        if path == "/company":
            self._send(200, COMPANY)
        elif path == "/echo":
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"null")
            self._send(200, {"method": self.command, "received": body, "query": query})
        elif path == "/text":
            self._send(200, "   hello world   ", ctype="text/plain")
        elif path == "/html":
            self._send(200, "<html><body>not json</body></html>", ctype="text/html")
        elif path == "/q":
            self._send(200, {"query": {k: v[0] for k, v in query.items()}})
        elif path == "/setcookie":
            self._send(200, {"ok": True}, headers={"Set-Cookie": "sid=row1; Path=/"})
        elif path == "/headers":
            self._send(200, {"cookie": self.headers.get("Cookie"), "key": self.headers.get("X-Api-Key")})
        elif path == "/redir":
            self._send(302, {}, headers={"Location": query["to"][0]})
        elif path == "/loop":
            self._send(302, {}, headers={"Location": "/loop"})
        elif path.startswith("/secretpath/"):
            self._send(400, "nope", ctype="text/plain")
        elif path == "/auth":
            token = (self.headers.get("Authorization") or "").split()[-1]
            self._send(401, f"invalid token {token}", ctype="text/plain")
        elif path == "/echo-error":
            length = int(self.headers.get("Content-Length") or 0)
            self._send(400, "bad body " + self.rfile.read(length).decode(), ctype="text/plain")
        elif path == "/long":
            self._send(400, "x" * 195 + CTX_SECRET + " tail", ctype="text/plain")
        elif path == "/missing":
            self._send(404, {"error": "not found"})
        elif path == "/bad":
            # Reflects the auth header back, like some APIs do in error bodies.
            self._send(400, f"bad key {self.headers.get('Authorization')}", ctype="text/plain")
        elif path == "/flaky":
            if _hit(key) == 1:
                self._send(429, {"error": "slow down"}, headers={"Retry-After": "0"})
            else:
                self._send(200, {"ok": True})
        elif path == "/retry-after":
            if _hit(key) == 1:
                self._send(429, {"error": "slow down"}, headers={"Retry-After": "5"})
            else:
                self._send(200, {"ok": True})
        elif path == "/down":
            self._send(503, {"error": "unavailable"})
        elif path == "/slow":
            time.sleep(0.5)
            self._send(200, {"ok": True})
        else:
            self._send(500, {"error": "no route"})

    do_GET = _route
    do_POST = _route


class HttpColumnTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        self.ctx = Context()
        patcher = mock.patch.multiple(col, BACKOFF_BASE=0.001, BACKOFF_MAX=0.01)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_col(self, **cfg):
        cfg.setdefault("name", "c")
        cfg.setdefault("type", "http")
        return col.run(cfg, self.ctx)

    # ------------------------------------------------------------ success

    def test_get_with_extract(self) -> None:
        r = self.run_col(url=f"{self.base}/company", extract="data.company.employees")
        self.assertEqual(r.status, OK)
        self.assertEqual(r.value, "120")
        self.assertEqual(r.meta["status"], 200)
        self.assertEqual(r.meta["attempts"], 1)
        self.assertIn("elapsed_ms", r.meta)

    def test_extract_list_index_and_serialisation(self) -> None:
        self.assertEqual(self.run_col(url=f"{self.base}/company", extract="results.1.name").value, "second")
        self.assertEqual(self.run_col(url=f"{self.base}/company", extract="data.company.tags").value, '["a","b"]')
        self.assertEqual(self.run_col(url=f"{self.base}/company", extract="data.company.public").value, "false")
        self.assertEqual(self.run_col(url=f"{self.base}/company", extract="data.company.ceo").status, EMPTY)

    def test_post_json_echo(self) -> None:
        r = self.run_col(
            url=f"{self.base}/echo", method="post", json={"domain": "acme.com", "n": 2},
            params={"q": "x"}, extract="received",
        )
        self.assertEqual(r.status, OK)
        self.assertEqual(json.loads(r.value), {"domain": "acme.com", "n": 2})

    def test_raw_body(self) -> None:
        r = self.run_col(url=f"{self.base}/echo", method="POST", body='{"a": 1}', extract="received.a")
        self.assertEqual(r.value, "1")

    def test_fields(self) -> None:
        r = self.run_col(
            url=f"{self.base}/company",
            extract="data.company.name",
            fields={"employees": "data.size", "industry": "data.industry", "nope": "data.missing"},
        )
        self.assertEqual(r.status, OK)
        self.assertEqual(r.value, "Acme")
        self.assertEqual(r.fields, {"employees": "51-200", "industry": "Software"})

    def test_text_without_extract(self) -> None:
        r = self.run_col(url=f"{self.base}/text")
        self.assertEqual(r.value, "hello world")
        r = self.run_col(url=f"{self.base}/text", max_chars=5)
        self.assertEqual(r.value, "hello")

    def test_cost_charged_only_on_non_empty(self) -> None:
        r = self.run_col(url=f"{self.base}/company", extract="data.size", cost_per_call=0.01)
        self.assertEqual(r.cost_usd, 0.01)
        r = self.run_col(url=f"{self.base}/company", extract="data.nothing", cost_per_call=0.01)
        self.assertEqual(r.status, EMPTY)
        self.assertEqual(r.cost_usd, 0.0)
        self.assertAlmostEqual(col.estimate({"cost_per_call": 0.01}, 100, self.ctx), 1.0)

    # ------------------------------------------------------------ empty and failures

    def test_missing_path_is_empty(self) -> None:
        r = self.run_col(url=f"{self.base}/company", extract="data.company.revenue")
        self.assertEqual(r.status, EMPTY)
        self.assertEqual(r.error, "")

    def test_404_is_empty(self) -> None:
        r = self.run_col(url=f"{self.base}/missing", extract="x")
        self.assertEqual(r.status, EMPTY)
        self.assertEqual(r.meta["status"], 404)

    def test_400_is_permanent_error(self) -> None:
        r = self.run_col(url=f"{self.base}/bad")
        self.assertEqual(r.status, ERROR)
        self.assertFalse(r.retryable)
        self.assertIn("400", r.error)
        self.assertEqual(r.meta["attempts"], 1)

    def test_429_then_200(self) -> None:
        r = self.run_col(url=f"{self.base}/flaky?k=a", extract="ok")
        self.assertEqual(r.status, OK)
        self.assertEqual(r.value, "true")
        self.assertEqual(r.meta["attempts"], 2)

    def test_retry_after_is_capped(self) -> None:
        with mock.patch.object(col, "RETRY_AFTER_CAP", 0.05):
            t0 = time.monotonic()
            r = self.run_col(url=f"{self.base}/retry-after?k=b", extract="ok")
        self.assertEqual(r.status, OK)
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_exhausted_retries(self) -> None:
        r = self.run_col(url=f"{self.base}/down", retries=2)
        self.assertEqual(r.status, ERROR)
        self.assertTrue(r.retryable)
        self.assertIn("503", r.error)
        self.assertEqual(r.meta["attempts"], 3)

    def test_timeout_retries_then_fails(self) -> None:
        r = self.run_col(url=f"{self.base}/slow", timeout=0.1, retries=1)
        self.assertEqual(r.status, ERROR)
        self.assertTrue(r.retryable)
        self.assertIn("timeout", r.error)
        self.assertEqual(r.meta["attempts"], 2)

    def test_non_json_with_extract(self) -> None:
        r = self.run_col(url=f"{self.base}/html", extract="a.b")
        self.assertEqual(r.status, ERROR)
        self.assertFalse(r.retryable)
        self.assertIn("not JSON", r.error)

    def test_empty_url_skipped(self) -> None:
        self.assertEqual(self.run_col(url="").status, SKIPPED)
        self.assertEqual(self.run_col(url="   ").status, SKIPPED)
        self.assertEqual(self.run_col(url="https://").status, SKIPPED)

    def test_bad_scheme(self) -> None:
        for url in ("ftp://example.com/x", "file:///etc/passwd", "acme.com"):
            r = self.run_col(url=url)
            self.assertEqual(r.status, ERROR, url)
            self.assertFalse(r.retryable, url)

    def test_connection_error_is_retryable(self) -> None:
        # Port 1 on localhost is closed; nothing leaves the machine.
        r = self.run_col(url="http://127.0.0.1:1/x", retries=1, timeout=1)
        self.assertEqual(r.status, ERROR)
        self.assertTrue(r.retryable)
        self.assertEqual(r.meta["attempts"], 2)

    # ------------------------------------------------------------ secrets

    def test_no_secrets_in_source_meta_or_error(self) -> None:
        cfgs = [
            dict(url=f"{self.base}/bad?api_key={SECRET}", headers={"Authorization": f"Bearer {SECRET}"}),
            dict(url=f"{self.base}/bad", headers={"Authorization": SECRET}, params={"key": SECRET}),
            dict(url=f"{self.base}/company?api_key={SECRET}", headers={"X-Key": SECRET}, extract="data.size"),
            dict(url=f"http://127.0.0.1:1/x?api_key={SECRET}", headers={"X-Key": SECRET}, retries=0),
        ]
        for cfg in cfgs:
            r = self.run_col(**cfg)
            blob = json.dumps({"source": r.source, "meta": r.meta, "error": r.error})
            self.assertNotIn(SECRET, blob, cfg["url"])
            self.assertNotIn("?", r.source)
        r = self.run_col(**cfgs[0])
        self.assertEqual(r.source, f"{self.base}/bad")

    # ------------------------------------------------------------ validate

    def test_validate(self) -> None:
        ok = {"name": "c", "type": "http", "url": "https://api.example.com/{{domain}}",
              "headers": {"Authorization": "Bearer {{env.KEY}}"}, "fields": {"a": "x.y"}, "retries": 2}
        self.assertEqual(col.validate(ok, self.ctx), [])
        self.assertTrue(col.validate({"type": "http"}, self.ctx))
        self.assertTrue(col.validate({"url": 5}, self.ctx))
        self.assertTrue(col.validate({"url": "ftp://x.com"}, self.ctx))
        self.assertTrue(col.validate({"url": "https://x.com", "method": "FETCH"}, self.ctx))
        self.assertTrue(col.validate({"url": "https://x.com", "headers": ["a"]}, self.ctx))
        self.assertTrue(col.validate({"url": "https://x.com", "fields": {"a": 1}}, self.ctx))
        self.assertTrue(col.validate({"url": "https://x.com", "json": {}, "body": "x"}, self.ctx))
        self.assertTrue(col.validate({"url": "https://x.com", "timeout": -1}, self.ctx))
        self.assertTrue(col.validate({"url": "https://x.com", "empty_status": [99]}, self.ctx))
        self.assertTrue(col.validate({"url": "https://x.com", "extrct": "a"}, self.ctx))

    # ------------------------------------------------------------ review fixes

    def test_params_merge_with_url_query(self) -> None:
        r = self.run_col(url=f"{self.base}/q?a=1&b=9", params={"b": 2, "c": "x y"}, extract="query")
        self.assertEqual(json.loads(r.value), {"a": "1", "b": "2", "c": "x y"})

    def test_no_cookies_across_rows(self) -> None:
        self.assertEqual(self.run_col(url=f"{self.base}/setcookie").status, OK)
        r = self.run_col(url=f"{self.base}/headers", extract="cookie")
        self.assertEqual(r.status, EMPTY)  # no Cookie header sent

    def test_redirect_same_host_keeps_headers(self) -> None:
        to = f"{self.base}/headers"
        r = self.run_col(url=f"{self.base}/redir?to={to}", headers={"X-Api-Key": SECRET}, extract="key")
        self.assertEqual(r.value, SECRET)

    def test_redirect_other_host_drops_headers(self) -> None:
        other = self.base.replace("127.0.0.1", "localhost")
        r = self.run_col(url=f"{self.base}/redir?to={other}/headers", headers={"X-Api-Key": SECRET},
                         fields={"key": "key"}, extract="key")
        self.assertEqual(r.status, EMPTY)  # reached the other host, header absent
        self.assertEqual(r.meta["status"], 200)

    def test_redirect_cap(self) -> None:
        r = self.run_col(url=f"{self.base}/loop")
        self.assertEqual(r.status, ERROR)
        self.assertFalse(r.retryable)
        self.assertIn("redirects", r.error)

    def test_redirect_https_to_http_refused(self) -> None:
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(str(request.url))
            return httpx.Response(302, headers={"Location": "http://api.test/next"})

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(col._RedirectError):
                col._send(client, "GET", "https://api.test/start", {"X-Api-Key": "k"}, None, 5, set())
        self.assertEqual(seen, ["https://api.test/start"])

    def test_ctx_scrub_path_secret(self) -> None:
        ctx = Context(secrets=(CTX_SECRET,))
        r = col.run({"url": f"{self.base}/secretpath/{CTX_SECRET}"}, ctx)
        self.assertEqual(r.status, ERROR)
        self.assertNotIn(CTX_SECRET, r.source + r.error)
        self.assertIn("/secretpath/***", r.source)

    def test_ctx_scrub_bare_token_in_error(self) -> None:
        ctx = Context(secrets=(CTX_SECRET,))
        r = col.run({"url": f"{self.base}/auth", "headers": {"Authorization": f"Bearer {CTX_SECRET}"}}, ctx)
        self.assertIn("401", r.error)
        self.assertNotIn(CTX_SECRET, r.error)

    def test_ctx_scrub_json_body_secret(self) -> None:
        ctx = Context(secrets=(CTX_SECRET,))
        r = col.run({"url": f"{self.base}/echo-error", "method": "POST", "json": {"key": CTX_SECRET}}, ctx)
        self.assertIn("bad body", r.error)
        self.assertNotIn(CTX_SECRET, r.error)

    def test_scrub_before_truncate(self) -> None:
        ctx = Context(secrets=(CTX_SECRET,))
        r = col.run({"url": f"{self.base}/long"}, ctx)
        self.assertIn("x" * 195 + "***", r.error)
        self.assertNotIn("the-", r.error)

    def test_run_never_raises(self) -> None:
        r = col.run({"url": f"{self.base}/company", "headers": "not a table", "fields": 3}, self.ctx)
        self.assertIn(r.status, (OK, EMPTY, ERROR))


if __name__ == "__main__":
    unittest.main()
