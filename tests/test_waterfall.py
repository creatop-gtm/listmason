"""Tests for the waterfall column, against a local server only."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from listmason import providers as P
from listmason.columns import waterfall
from listmason.columns.base import EMPTY, ERROR, OK, SKIPPED, Context

CALLS: list[str] = []
FOUND = {
    "one": {"ann": "ann@acme.com", "risky": "risky@catch.com", "same": "same@acme.com"},
    "two": {"Bob Lee": "bob@acme.com", "Ann Fox": "ann@acme.com", "same": "same@acme.com"},
}
VERDICT = {"ann@acme.com": "valid", "bob@acme.com": "valid", "risky@catch.com": "catch-all"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        CALLS.append(self.path)
        if self.path == "/one/email":
            who = body["linkedin_url"].rsplit("/", 1)[-1]
            if who == "err":
                return self._send(500, {"error": "down"})
            email = FOUND["one"].get(who)
            return self._send(200, {"found": bool(email), "email": email})
        if self.path == "/two/email":
            key = "same" if body.get("domain") == "same.com" else body.get("name")
            email = FOUND["two"].get(key)
            return self._send(200, {"found": bool(email), "email": email})
        if self.path == "/chk":
            return self._send(200, {"status": VERDICT.get(body["email"], "invalid")})
        self._send(404, {})

    def _send(self, status, doc):
        raw = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


FILE = """
name = "{title}"
kinds = ["{kind}"]
base_url = "{base}"
key_env = "{key_env}"
headers = {{ "x-api-key" = "{{{{key}}}}" }}
{actions}
"""
ONE = """
found = "found"

[actions.email]
doc = "Work email from LinkedIn."
job = "work_email"
path = "/one/email"
inputs = ["linkedin_url"]
json = { linkedin_url = "{{linkedin_url}}" }
value = "email"
cost_per_hit = 0.0
"""
TWO = """
found = "found"

[actions.email]
doc = "Work email from a name and domain."
job = "work_email"
path = "/two/email"
inputs = ["full_name", "domain"]
json = { name = "{{full_name}}", domain = "{{domain}}" }
value = "email"
cost_per_hit = 0.01

[actions.phone]
doc = "A phone."
job = "phone"
path = "/two/phone"
inputs = ["linkedin_url"]
json = { linkedin_url = "{{linkedin_url}}" }
value = "phone"
"""
CHK = """
[actions.verify]
doc = "Checks an address."
job = "verify_email"
path = "/chk"
inputs = ["email"]
json = { email = "{{email}}" }
value = "status"
verdicts = { valid = "safe", "catch-all" = "risky", invalid = "invalid" }
"""


class WaterfallTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        for name, title, kind, key_env, actions in (("one", "One", "data", "ONE_KEY", ONE),
                                                     ("two", "Two", "data", "TWO_KEY", TWO),
                                                     ("chk", "Chk", "verify", "CHK_KEY", CHK)):
            text = FILE.format(title=title, kind=kind, base=base, key_env=key_env, actions="{actions}")
            (d / f"{name}.toml").write_text(text.replace("{actions}", actions))
        cls.env = mock.patch.dict(os.environ, {P.ENV_DIR: str(d)})
        cls.env.start()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        CALLS.clear()
        self.ctx = Context(env={"ONE_KEY": "k1", "TWO_KEY": "k2", "CHK_KEY": "k3"})

    def cfg(self, **kw):
        base = {"job": "work_email", "steps": ["one.email", "two.email"],
                "inputs": {"linkedin_url": "", "first_name": "", "last_name": "", "domain": ""}}
        base.update(kw)
        return base

    def test_files_are_clean(self):
        for name in ("one", "two", "chk"):
            self.assertEqual(P.problems(P.load(name)), [], name)

    def test_first_step_finds_and_the_rest_are_not_asked(self):
        r = waterfall.run(self.cfg(inputs={"linkedin_url": "https://www.linkedin.com/in/ann", "domain": "acme.com",
                                           "first_name": "Bob", "last_name": "Lee"}), self.ctx)
        self.assertEqual((r.status, r.value, r.fields["found_by"]), (OK, "ann@acme.com", "One"))
        self.assertEqual(CALLS, ["/one/email"])

    def test_a_miss_moves_on_and_name_is_built_from_first_and_last(self):
        r = waterfall.run(self.cfg(inputs={"linkedin_url": "https://www.linkedin.com/in/nobody",
                                           "first_name": "Bob", "last_name": "Lee", "domain": "acme.com"}), self.ctx)
        self.assertEqual((r.value, r.fields["found_by"], r.cost_usd), ("bob@acme.com", "Two", 0.01))
        self.assertEqual(r.fields["tried"], "One: none; Two: found")

    def test_a_step_without_its_inputs_is_passed_over_without_a_call(self):
        r = waterfall.run(self.cfg(inputs={"first_name": "Bob", "last_name": "Lee", "domain": "acme.com"}), self.ctx)
        self.assertEqual(r.value, "bob@acme.com")
        self.assertEqual(CALLS, ["/two/email"])
        self.assertIn("One: needs linkedin_url", r.fields["tried"])

    def test_no_step_can_run(self):
        r = waterfall.run(self.cfg(inputs={"domain": "acme.com"}), self.ctx)
        self.assertEqual(r.status, SKIPPED)

    def test_everyone_misses(self):
        r = waterfall.run(self.cfg(inputs={"linkedin_url": "https://www.linkedin.com/in/x", "first_name": "No",
                                           "last_name": "One", "domain": "acme.com"}), self.ctx)
        self.assertEqual((r.status, r.cost_usd), (EMPTY, 0.0))
        self.assertEqual(r.meta["tried"], ["One: none", "Two: none"])
        self.assertEqual(r.fields, {"tried": "One: none; Two: none"})  # the trail reaches the output on a miss too

    def test_verified_safe_stops(self):
        r = waterfall.run(self.cfg(verify="chk", cost_per_check=0.002,
                                   inputs={"linkedin_url": "https://www.linkedin.com/in/ann"}), self.ctx)
        self.assertEqual((r.value, r.fields["check"], r.cost_usd), ("ann@acme.com", "safe", 0.002))

    def test_risky_moves_on_and_is_kept_as_the_fallback(self):
        r = waterfall.run(self.cfg(verify="chk", cost_per_check=0.002,
                                   inputs={"linkedin_url": "https://www.linkedin.com/in/risky", "first_name": "No",
                                           "last_name": "Body", "domain": "acme.com"}), self.ctx)
        self.assertEqual((r.status, r.value, r.fields["check"]), (OK, "risky@catch.com", "risky"))
        self.assertEqual(r.meta["flags"], ["fallback"])
        self.assertEqual(CALLS, ["/one/email", "/chk", "/two/email"])

    def test_risky_then_safe_takes_the_safe_one(self):
        r = waterfall.run(self.cfg(verify="chk", cost_per_check=0.002,
                                   inputs={"linkedin_url": "https://www.linkedin.com/in/risky", "first_name": "Bob",
                                           "last_name": "Lee", "domain": "acme.com"}), self.ctx)
        self.assertEqual((r.value, r.fields["found_by"], r.fields["check"]), ("bob@acme.com", "Two", "safe"))

    def test_accept_risky_stops_at_risky(self):
        r = waterfall.run(self.cfg(verify="chk", cost_per_check=0.002, accept="safe_risky",
                                   inputs={"linkedin_url": "https://www.linkedin.com/in/risky", "first_name": "Bob",
                                           "last_name": "Lee", "domain": "acme.com"}), self.ctx)
        self.assertEqual((r.value, r.fields["check"]), ("risky@catch.com", "risky"))
        self.assertNotIn("/two/email", CALLS)

    def test_invalid_is_never_kept(self):
        VERDICT["same@acme.com"] = "invalid"
        r = waterfall.run(self.cfg(verify="chk", cost_per_check=0.002,
                                   inputs={"linkedin_url": "https://www.linkedin.com/in/same", "first_name": "X",
                                           "last_name": "Y", "domain": "same.com"}), self.ctx)
        self.assertEqual(r.status, EMPTY)
        self.assertEqual(CALLS.count("/chk"), 1)  # the same address is checked once

    def test_an_error_moves_on(self):
        r = waterfall.run(self.cfg(inputs={"linkedin_url": "https://www.linkedin.com/in/err", "first_name": "Bob",
                                           "last_name": "Lee", "domain": "acme.com"}, timeout=5), self.ctx)
        self.assertEqual((r.status, r.value), (OK, "bob@acme.com"))

    def test_an_error_and_no_find_is_an_error(self):
        with mock.patch("listmason.columns.http.BACKOFF_BASE", 0.0):
            r = waterfall.run(self.cfg(steps=["one.email"],
                                       inputs={"linkedin_url": "https://www.linkedin.com/in/err"}), self.ctx)
        self.assertEqual(r.status, ERROR)
        self.assertTrue(r.retryable)

    def test_switched_off_step_is_not_asked(self):
        r = waterfall.run(self.cfg(steps=[{"use": "one.email", "off": True}, "two.email"],
                                   inputs={"linkedin_url": "https://www.linkedin.com/in/ann", "first_name": "Bob",
                                           "last_name": "Lee", "domain": "acme.com"}), self.ctx)
        self.assertEqual(r.fields["found_by"], "Two")

    def test_validate(self):
        ok = self.cfg(inputs={"linkedin_url": "{{linkedin}}"})
        self.assertEqual(waterfall.validate(ok, self.ctx), [])
        self.assertTrue(any("does not find work_email" in p for p in
                            waterfall.validate(self.cfg(steps=["two.phone"], inputs={"linkedin_url": "x"}), self.ctx)))
        self.assertTrue(any("Two has no key" in p for p in
                            waterfall.validate(ok, Context(env={"ONE_KEY": "k"}))))
        self.assertTrue(any("no switched-on step can run" in p for p in
                            waterfall.validate(self.cfg(steps=["one.email"], inputs={"domain": "x"}), self.ctx)))
        self.assertTrue(any("only works on email jobs" in p for p in
                            waterfall.validate({"job": "phone", "steps": ["two.phone"], "verify": "chk",
                                                "cost_per_check": 0.0, "inputs": {"linkedin_url": "x"}}, self.ctx)))
        self.assertTrue(any("cost_per_check is required" in p for p in
                            waterfall.validate({**ok, "verify": "chk"}, self.ctx)))

    def test_the_website_goes_before_the_company_name(self):
        for step, sent in (("findymail.email_by_name", "domain"), ("icypeas.email", "domainOrCompany")):
            provider, name = step.split(".")
            action = P.load(provider)["actions"][name]
            for given, wanted in (({"company": "Acme Inc", "domain": "https://www.acme.com/about"}, "acme.com"),
                                  ({"company": "Acme Inc"}, "Acme Inc"), ({"domain": "acme.com"}, "acme.com")):
                values = {n: P.clean(action.get("clean", {}).get(n, "text"), waterfall._input({"full_name": "Ann Lee", **given}, n))
                          for n in action["inputs"] + action["optional"]}
                with self.subTest(step, given=given):
                    self.assertTrue(all(values[n] for n in action["inputs"]))
                    self.assertEqual(P.render(action["json"], values)[sent], wanted)

    def test_estimate_is_the_worst_case(self):
        self.assertAlmostEqual(waterfall.estimate(self.cfg(verify="chk", cost_per_check=0.002), 10, self.ctx),
                               10 * (0.0 + 0.01 + 2 * 0.002))

    def test_field_names(self):
        self.assertEqual(waterfall.field_names({}), ["found_by", "tried"])
        self.assertEqual(waterfall.field_names({"verify": "chk"}), ["found_by", "tried", "check", "check_reason"])


if __name__ == "__main__":
    unittest.main()
