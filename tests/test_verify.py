"""The verify column type against a local stand-in for DeBounce, and the core
features built for it: answers that are not cached, cache expiry, and only_if."""

import csv
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from listmason import credits, runner, spec as specs, table as tables
from listmason.cache import Cache
from listmason.columns import verify
from listmason.columns.base import ERROR, OK, SKIPPED, Context

KEY = "k3y-s3cr3t-0001"
ANSWERS = {
    "safe": ("5", "Safe to Send", "Deliverable"),
    "risky": ("4", "Risky", "Accept All"),
    "invalid": ("6", "Invalid", "Bounce, Role"),
    "unknown": ("7", "Unknown", "Unknown"),
}


class FakeDeBounce(BaseHTTPRequestHandler):
    calls: list = []
    busy_seen: set = set()

    def log_message(self, *args):
        pass

    def reply(self, status, body):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        query = parse_qs(urlparse(self.path).query)
        email, key = query.get("email", [""])[0], query.get("api", [""])[0]
        type(self).calls.append(query)
        name = email.split("@")[0]
        if key != KEY:
            return self.reply(401, {"debounce": {"error": "Wrong API", "code": "0"}, "success": "0"})
        if name == "nocredits":
            return self.reply(402, {"debounce": {"error": "Credits Low", "code": "0"}, "success": "0"})
        if name == "busy" and email not in type(self).busy_seen:
            type(self).busy_seen.add(email)
            # The trap: a rejection that arrives as a 200 and looks like an answer.
            return self.reply(200, {"debounce": {"error": "Maximum concurrent calls reached", "code": "0"},
                                    "success": "0"})
        if name == "verybusy" and type(self).calls.count(query) <= 7:
            return self.reply(200, {"debounce": {"error": "Maximum concurrent calls reached", "code": "0"},
                                    "success": "0"})
        if name == "broken":
            return self.reply(500, f"upstream exploded for key {key}".encode())
        code, result, reason = ANSWERS.get(name, ANSWERS["safe"])
        self.reply(200, {"debounce": {"email": email, "code": code, "role": str(name == "invalid").lower(),
                                      "free_email": "false", "result": result, "reason": reason,
                                      "send_transactional": "1", "did_you_mean": ""},
                         "success": "1", "balance": "329918"})


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeDeBounce)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/v1/"
        cls.patches = [mock.patch.object(verify, "DEBOUNCE_URL", cls.url),
                       mock.patch.object(verify, "BACKOFF_BASE", 0.001),
                       mock.patch.object(verify, "BUSY_WAIT", 0.001)]
        for p in cls.patches:
            p.start()

    @classmethod
    def tearDownClass(cls):
        for p in cls.patches:
            p.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeDeBounce.calls.clear()
        FakeDeBounce.busy_seen.clear()
        self.ctx = Context(env={"DEBOUNCE_API_KEY": KEY}, secrets=(KEY,))

    def run_one(self, email, **cfg):
        return verify.run({"email": email, "cost_per_check": 0.001, **cfg}, self.ctx)


class OneAddress(Base):
    def test_the_four_verdicts(self):
        for name in ("safe", "risky", "invalid", "unknown"):
            r = self.run_one(f"{name}@acme.com")
            self.assertEqual((r.status, r.value, credits.of(r), r.cost_usd), (OK, name, {"debounce": 1}, 0.0), name)
        r = self.run_one("invalid@acme.com")
        self.assertEqual(r.fields, {"reason": "bounce+role", "role": "true", "free": "false", "did_you_mean": ""})
        self.assertEqual(self.run_one("risky@acme.com").fields["reason"], "accept_all")
        self.assertEqual(r.meta["balance"], 329918)

    def test_unknown_is_reported_but_not_cacheable(self):
        self.assertFalse(self.run_one("unknown@acme.com").cacheable)
        self.assertTrue(self.run_one("safe@acme.com").cacheable)

    def test_empty_is_skipped_and_bad_syntax_costs_nothing(self):
        self.assertEqual(self.run_one("  ").status, SKIPPED)
        for bad in ("not-an-email", "two@@signs.com", "spaces in@x.com", "nodot@localhost"):
            r = self.run_one(bad)
            self.assertEqual((r.value, r.fields["reason"], credits.of(r), r.source), ("invalid", "syntax", {}, "local"))
        self.assertEqual(FakeDeBounce.calls, [])

    def test_a_rejection_dressed_as_an_answer_is_retried_not_stored(self):
        r = self.run_one("busy@acme.com")
        self.assertEqual((r.status, r.value, r.meta["attempts"]), (OK, "safe", 2))
        self.assertEqual(credits.of(r), {"debounce": 1})  # charged once, for the real answer

    def test_a_long_busy_spell_gets_its_own_retries(self):
        # Seven busy answers in a row: more than the ordinary three retries allow.
        r = self.run_one("verybusy@acme.com")
        self.assertEqual((r.status, r.value, r.meta["attempts"]), (OK, "safe", 8))

    def test_busy_retries_run_out_too(self):
        r = self.run_one("verybusy@acme.com", retries=0)
        self.assertEqual((r.status, r.retryable, r.meta["attempts"]), (ERROR, True, 7))
        self.assertIn("concurrent", r.error)

    def test_wrong_key_and_no_credits_stop_without_retrying(self):
        ctx = Context(env={"DEBOUNCE_API_KEY": "wrong-key-000"}, secrets=("wrong-key-000",))
        r = verify.run({"email": "safe@acme.com", "cost_per_check": 0.001}, ctx)
        self.assertEqual((r.status, r.retryable, r.meta["attempts"]), (ERROR, False, 1))
        self.assertIn("rejected the API key", r.error)
        r = self.run_one("nocredits@acme.com")
        self.assertEqual((r.status, r.error, r.meta["attempts"]), (ERROR, "out of DeBounce credits", 1))

    def test_no_answer_after_retries_is_a_retryable_error_without_the_key(self):
        r = self.run_one("broken@acme.com", retries=2)
        self.assertEqual((r.status, r.retryable, r.meta["attempts"], r.cost_usd), (ERROR, True, 3, 0.0))
        self.assertIn("http 500", r.error)
        for text in (r.error, r.source, json.dumps(r.meta)):
            self.assertNotIn(KEY, text)

    def test_timeout_is_retried(self):
        with mock.patch.object(verify, "DEBOUNCE_URL", "http://10.255.255.1:9/"):
            r = self.run_one("safe@acme.com", timeout=1, retries=0)
        self.assertEqual((r.status, r.retryable), (ERROR, True))

    def test_gsuite_is_passed_only_when_asked(self):
        self.run_one("safe@acme.com")
        self.run_one("safe@other.com", gsuite=True)
        self.assertNotIn("gsuite", FakeDeBounce.calls[0])
        self.assertEqual(FakeDeBounce.calls[1]["gsuite"], ["true"])
        self.assertEqual(set(FakeDeBounce.calls[0]), {"api", "email"})  # never the paid extras

    def test_validate(self):
        good = {"name": "v", "type": "verify", "email": "{{email}}", "cost_per_check": 0.001, "workers": 5}
        self.assertEqual(verify.validate(good, self.ctx), [])
        problems = verify.validate({"workers": 8, "append": True, "provider": "guess"}, Context())
        for needle in ("email is required", "no API key", "unknown key 'append'",
                       "unknown provider"):
            self.assertTrue(any(needle in p for p in problems), needle)
        self.assertTrue(any("over debounce's limit of 5" in p
                            for p in verify.validate({**good, "workers": 8}, self.ctx)))
        self.assertEqual((verify.credits(good), verify.estimate(good, 2000, self.ctx)), ({"debounce": 1}, 0.0))
        del good["cost_per_check"]  # an older spec's price is allowed, and not needed
        self.assertEqual(verify.validate(good, self.ctx), [])


class InARun(Base):
    SPEC = """
key = "email"

[budget]
max_usd = 1.00

[[column]]
name = "email_check"
type = "verify"
email = "{{email}}"
cost_per_check = 0.001

[[column]]
name = "note"
type = "check"
text = "{{company}} is worth writing to."
only_if = { email_check = ["safe", "risky"], email_check_role = "false" }
"""

    def go(self, tmp, cache, emails):
        (tmp / "list.csv").write_text("email,company\n" + "".join(f"{e},Co {i}\n" for i, e in enumerate(emails)),
                                      encoding="utf-8")
        (tmp / "job.toml").write_text(self.SPEC, encoding="utf-8")
        spec, table = specs.load(tmp / "job.toml"), tables.read(tmp / "list.csv")
        from listmason.columns import check
        registry = {"verify": verify, "check": check}
        self.assertEqual(specs.check(spec, table, registry, self.ctx), [])
        summary = runner.execute(spec, table, registry, self.ctx, cache, mode="run", out_root=tmp / "runs", quiet=True)
        with open(summary["output_csv"], encoding="utf-8") as handle:
            return summary, list(csv.DictReader(handle))

    def test_verdicts_gate_later_columns_and_unknown_is_asked_again(self):
        emails = ["safe@a.com", "risky@b.com", "invalid@c.com", "unknown@d.com", "bad-address"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp, cache = Path(tmp), Cache(Path(tmp) / "cache.sqlite")
            summary, rows = self.go(tmp, cache, emails)
            self.assertEqual([r["email_check"] for r in rows], ["safe", "risky", "invalid", "unknown", "invalid"])
            self.assertEqual(summary["new_columns"][:5], ["email_check", "email_check_reason", "email_check_role",
                                                          "email_check_free", "email_check_did_you_mean"])
            # only safe and risky non-role rows reach the next column
            self.assertEqual([bool(r["note"]) for r in rows], [True, True, False, False, False])
            self.assertEqual((summary["credits"], summary["cost_usd"]), ({"debounce": 4}, 0.0))  # four calls; the malformed one was free
            self.assertEqual(len(FakeDeBounce.calls), 4)
            cells = [json.loads(line) for line in (Path(summary["out_dir"]) / "cells.jsonl").read_text(encoding="utf-8").splitlines()]
            skipped = [c["error"] for c in cells if c["column"] == "note" and c["status"] == "skipped"]
            self.assertIn("email_check is invalid, not safe or risky", skipped)

            summary, rows = self.go(tmp, cache, emails)
            self.assertEqual(len(FakeDeBounce.calls), 5)          # only unknown@ was asked again
            self.assertEqual(FakeDeBounce.calls[-1]["email"], ["unknown@d.com"])
            self.assertEqual(summary["credits"], {"debounce": 1})
            for path in list(Path(summary["out_dir"]).iterdir()) + [tmp / "cache.sqlite"]:
                self.assertNotIn(KEY.encode(), path.read_bytes(), path.name)
            cache.close()

    def test_cached_verdicts_expire(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp, cache = Path(tmp), Cache(Path(tmp) / "cache.sqlite")
            self.go(tmp, cache, ["safe@a.com"])
            self.go(tmp, cache, ["safe@a.com"])
            self.assertEqual(len(FakeDeBounce.calls), 1)
            real = time.time()
            with mock.patch("listmason.cache.time.time", lambda: real + 31 * 86400):  # 31 days later
                self.go(tmp, cache, ["safe@a.com"])
            self.assertEqual(len(FakeDeBounce.calls), 2)
            cache.close()

    def test_only_if_must_name_a_real_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "list.csv").write_text("email,company\na@b.com,Co\n", encoding="utf-8")
            (tmp / "job.toml").write_text(
                '[[column]]\nname="n"\ntype="check"\ntext="x"\nonly_if = { nope = "safe" }\ncache_days = -1\n',
                encoding="utf-8")
            from listmason.columns import check
            problems = specs.check(specs.load(tmp / "job.toml"), tables.read(tmp / "list.csv"), {"check": check}, self.ctx)
            self.assertTrue(any("only_if names 'nope'" in p for p in problems))
            self.assertTrue(any("cache_days" in p for p in problems))


if __name__ == "__main__":
    unittest.main()
