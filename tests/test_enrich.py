"""Tests for provider files and the enrich column, against a local server only."""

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
from listmason import runner, spec as specs, table as tables
from listmason.cache import Cache
from listmason.columns import enrich, registry
from listmason.columns.base import EMPTY, ERROR, OK, SKIPPED, Context

KEY = "test-key-very-secret-42"
SEEN: list[dict] = []
JOBS: dict[str, int] = {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        SEEN.append({"path": self.path, "body": body, "key": self.headers.get("x-api-key"),
                     "agent": self.headers.get("User-Agent")})
        if self.headers.get("x-api-key") != KEY:
            return self._send(401, {"error": f"bad key {self.headers.get('x-api-key')}"})
        if self.path == "/v1/domain":
            if body.get("domain") == "acme.com":
                return self._send(200, {"found": True, "url": "https://www.linkedin.com/company/acme",
                                        "name": "Acme", "extra": {"size": 42}})
            return self._send(200, {"found": False, "url": None, "name": None})
        if self.path == "/v1/status":
            if body.get("email") == "a@acme.com":
                return self._send(200, {"status": "ok", "results": {"who": "Ann"}})
            return self._send(200, {"status": "not_found", "results": {"who": None}})
        if self.path == "/v1/start":
            if not body.get("name"):
                return self._send(200, {"success": False, "validationErrors": [{"field": "name"}]})
            JOBS[body["name"]] = 0
            return self._send(200, {"item": {"_id": body["name"]}})
        if self.path == "/v1/read":
            JOBS[body["id"]] += 1
            if JOBS[body["id"]] < 3:
                return self._send(200, {"items": [{"status": "IN_PROGRESS"}]})
            if body["id"] == "ann":
                return self._send(200, {"items": [{"status": "FOUND", "results": {"emails": [{"email": "ann@acme.com"}]}}]})
            return self._send(200, {"items": [{"status": "NOT_FOUND", "results": {"emails": []}}]})
        if self.path == "/v1/search":
            hits = {"acme.com": [{"id": "p1"}], "gone.com": [{"id": "p9"}]}
            return self._send(200, {"people": hits.get(body.get("domain"), [])})
        if self.path == "/v1/open":
            return self._send(200, {"found": body["id"] == "p1", "who": "Ann", "title": "Head of Sales"})
        if self.path == "/v1/ask":
            JOBS[body["name"]] = 0
            return self._send(200, {"request": body["name"], "phone": {"status": "not_attempted" if body["name"] == "cy" else "pending"}})
        if self.path.startswith("/v1/answer/"):
            who = self.path.rsplit("/", 1)[1]
            JOBS[who] += 1
            if JOBS[who] < 3:
                return self._send(404, {"code": "RESULT_PENDING"})
            return self._send(200, {"found": who == "ann", "status": "success", "number": "+15550100" if who == "ann" else None})
        if self.path == "/v1/check":
            status = {"good@acme.com": "valid", "all@acme.com": "catch-all", "odd@acme.com": "weird"}.get(body["email"], "invalid")
            return self._send(200, {"status": status, "sub_status": "role_based" if status == "valid" else ""})
        if self.path == "/v1/packed":
            inner = {"found": True, "email": "ann@acme.com", "co": {"size": 9}} if body.get("who") == "ann" else {"found": False, "email": None}
            return self._send(200, {"items": [{"status": "complete", "output": json.dumps(inner)}]})
        if self.path == "/v1/refuses":
            return self._send(400, {"error": True, "error_code": "NO_MATCH" if body.get("who") == "nobody" else "INSUFFICIENT_CREDITS"})
        if self.path == "/v1/echo":
            return self._send(200, {"found": True, "echo": body})
        self._send(404, {})

    def _send(self, status, doc):
        raw = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


PROVIDER = """
name = "Test"
kinds = ["data"]
docs = "https://example.com"
base_url = "{base}"
key_env = "TEST_PROVIDER_KEY"
headers = {{ "x-api-key" = "{{{{key}}}}" }}
rate_per_second = 1000
max_workers = 4
found = "found"

[actions.domain]
doc = "A page from a domain."
path = "/v1/domain"
inputs = ["domain"]
clean = {{ domain = "domain" }}
json = {{ domain = "{{{{domain}}}}" }}
value = "url"
fields = {{ name = "name" }}

[actions.who]
doc = "Who is behind an email."
path = "/v1/status"
inputs = ["email"]
clean = {{ email = "email" }}
json = {{ email = "{{{{email}}}}" }}
found = "status"
found_is = "ok"
value = "results.who"

[actions.async]
doc = "Asynchronous: start, then read until done."
path = "/v1/start"
inputs = ["full_name"]
json = {{ name = "{{{{full_name}}}}" }}
error = "validationErrors"
found = "items.0.status"
found_is = ["FOUND"]
value = "items.0.results.emails.0.email"

[actions.async.poll]
id = "item._id"
path = "/v1/read"
json = {{ id = "{{{{id}}}}" }}
status = "items.0.status"
pending = ["IN_PROGRESS"]
every = 0.01
max_wait = 5

[actions.best]
doc = "Two calls: search, then open."
path = "/v1/search"
inputs = ["domain"]
json = {{ domain = "{{{{domain}}}}" }}
value = "who"
fields = {{ title = "title" }}

[actions.best.then]
id = "people.0.id"
path = "/v1/open"
json = {{ id = "{{{{id}}}}" }}

[actions.number]
doc = "Asynchronous, not ready is a 404, and sometimes there is nothing to wait for."
path = "/v1/ask"
inputs = ["full_name"]
json = {{ name = "{{{{full_name}}}}" }}
value = "number"

[actions.number.poll]
id = "request"
starts = "phone.status"
starts_is = "pending"
path = "/v1/answer/{{{{id}}}}"
status = "status"
pending = ["in_progress"]
pending_404 = true
every = 0.01
max_wait = 5

[actions.bad]
doc = "Never sends the name the server needs."
path = "/v1/start"
inputs = ["trigger"]
json = {{ other = "{{{{trigger}}}}" }}
error = "validationErrors"
value = "item._id"

[actions.packed]
doc = "JSON packed as text."
path = "/v1/packed"
inputs = ["who"]
json = {{ who = "{{{{who}}}}" }}
unwrap = "items.0.output"
found = "found"
value = "email"
fields = {{ size = "co.size" }}

[actions.refuses]
doc = "Answers a miss with a 400."
path = "/v1/refuses"
inputs = ["who"]
json = {{ who = "{{{{who}}}}" }}
miss_error = "NO_MATCH"
value = "email"

[actions.echo]
doc = "Echoes the body."
path = "/v1/echo"
inputs = ["titles"]
optional = ["note", "count"]
json = {{ titles = "{{{{titles:list}}}}", note = "{{{{note}}}}", count = "{{{{count:int}}}}", tiers = [ {{ t = "{{{{note}}}}" }} ] }}
value = "echo"
"""


CHECKER = """
name = "Checker"
kinds = ["verify"]
base_url = "{base}"
key_env = "TEST_PROVIDER_KEY"
headers = {{ "x-api-key" = "{{{{key}}}}" }}
max_workers = 3

[actions.verify]
doc = "Checks an address."
path = "/v1/check"
inputs = ["email"]
json = {{ email = "{{{{email}}}}" }}
value = "status"
fields = {{ reason = "sub_status" }}
verdicts = {{ valid = "safe", "catch-all" = "risky", invalid = "invalid" }}
"""


class EnrichTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        (cls.dir / "test.toml").write_text(PROVIDER.format(base=f"http://127.0.0.1:{cls.server.server_port}"))
        (cls.dir / "checker.toml").write_text(CHECKER.format(base=f"http://127.0.0.1:{cls.server.server_port}"))
        cls.env = mock.patch.dict(os.environ, {P.ENV_DIR: str(cls.dir)})
        cls.env.start()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        SEEN.clear()
        self.ctx = Context(env={"TEST_PROVIDER_KEY": KEY}, secrets=(KEY,))

    def run_cell(self, **cfg):
        return enrich.run({"provider": "test", **cfg}, self.ctx)

    def test_shipped_provider_files_are_clean(self):
        shipped = sorted(p.stem for p in P.SHIPPED.glob("*.toml"))
        self.assertGreaterEqual(len(shipped), 5)
        for name in shipped:
            self.assertEqual(P.problems(P.load(name)), [], name)

    def test_cleaners(self):
        self.assertEqual(P.clean("domain", "https://www.Acme.com/about?x=1"), "acme.com")
        self.assertEqual(P.clean("domain", "ann@acme.com"), "acme.com")
        self.assertEqual(P.clean("linkedin", "linkedin.com/in/ann/"), "https://www.linkedin.com/in/ann")
        self.assertEqual(P.clean("linkedin", "https://example.com/in/ann"), "")
        self.assertEqual(P.clean("email", " Ann@Acme.COM "), "ann@acme.com")

    def test_found_gives_value_and_fields(self):
        r = self.run_cell(action="domain", domain="https://www.acme.com/")
        self.assertEqual(r.status, OK)
        self.assertEqual(r.value, "https://www.linkedin.com/company/acme")
        self.assertEqual(r.fields, {"name": "Acme"})
        self.assertEqual(SEEN[-1]["body"], {"domain": "acme.com"})
        self.assertEqual(SEEN[-1]["agent"], "listmason")
        self.assertTrue(r.source.startswith("test.domain"))

    def test_found_false_is_empty_and_free(self):
        r = self.run_cell(action="domain", domain="nobody.com", cost_per_hit=0.5)
        self.assertEqual(r.status, EMPTY)
        self.assertEqual(r.cost_usd, 0.0)

    def test_found_is_a_value(self):
        self.assertEqual(self.run_cell(action="who", email="A@acme.com").value, "Ann")
        self.assertEqual(self.run_cell(action="who", email="b@acme.com").status, EMPTY)

    def test_cost_on_a_hit(self):
        self.assertEqual(self.run_cell(action="domain", domain="acme.com", cost_per_hit=0.01).cost_usd, 0.01)

    def test_empty_required_input_skips_without_a_call(self):
        r = self.run_cell(action="domain", domain="  ")
        self.assertEqual(r.status, SKIPPED)
        self.assertEqual(SEEN, [])

    def test_lists_numbers_and_empty_optionals(self):
        r = self.run_cell(action="echo", titles="CEO, Founder; VP Sales", count="3")
        self.assertEqual(r.status, OK)
        self.assertEqual(SEEN[-1]["body"], {"titles": ["CEO", "Founder", "VP Sales"], "count": 3})

    def test_spec_fields_add_to_the_actions(self):
        r = self.run_cell(action="domain", domain="acme.com", fields={"size": "extra.size"})
        self.assertEqual(r.fields, {"name": "Acme", "size": "42"})
        self.assertEqual(enrich.field_names({"provider": "test", "action": "domain", "fields": {"size": "x"}}),
                         ["name", "size"])

    def test_bad_key_is_an_error_without_the_key(self):
        r = enrich.run({"provider": "test", "action": "domain", "domain": "acme.com", "key": KEY + "x"}, self.ctx)
        self.assertEqual(r.status, ERROR)
        self.assertNotIn(KEY, r.error)

    def test_poll_until_done(self):
        r = self.run_cell(action="async", full_name="ann", cost_per_hit=0.02)
        self.assertEqual((r.status, r.value, r.cost_usd), (OK, "ann@acme.com", 0.02))
        self.assertEqual([c["path"] for c in SEEN], ["/v1/start", "/v1/read", "/v1/read", "/v1/read"])
        self.assertEqual(r.fields, {})

    def test_poll_miss_is_empty_and_free(self):
        r = self.run_cell(action="async", full_name="bob", cost_per_hit=0.02)
        self.assertEqual((r.status, r.cost_usd), (EMPTY, 0.0))

    def test_two_calls_find_then_read_and_only_the_read_is_charged(self):
        r = self.run_cell(action="best", domain="acme.com", cost_per_hit=0.02)
        self.assertEqual((r.status, r.value, r.fields, r.cost_usd), (OK, "Ann", {"title": "Head of Sales"}, 0.02))
        self.assertEqual([c["path"] for c in SEEN], ["/v1/search", "/v1/open"])
        SEEN.clear()
        r = self.run_cell(action="best", domain="nobody.com", cost_per_hit=0.02)  # nobody to read: one call, free
        self.assertEqual((r.status, r.cost_usd, [c["path"] for c in SEEN]), (EMPTY, 0.0, ["/v1/search"]))
        r = self.run_cell(action="best", domain="gone.com", cost_per_hit=0.02)
        self.assertEqual((r.status, r.cost_usd), (EMPTY, 0.0))

    def test_a_404_while_waiting_and_nothing_to_wait_for(self):
        r = self.run_cell(action="number", full_name="ann", cost_per_hit=0.1)
        self.assertEqual((r.status, r.value, r.cost_usd), (OK, "+15550100", 0.1))
        self.assertEqual(len(SEEN), 4)
        self.assertEqual(self.run_cell(action="number", full_name="bob", cost_per_hit=0.1).status, EMPTY)
        SEEN.clear()
        r = self.run_cell(action="number", full_name="cy", cost_per_hit=0.1)
        self.assertEqual((r.status, r.cost_usd, len(SEEN)), (EMPTY, 0.0, 1))

    def test_apollo_is_there_for_every_job_it_can_do(self):
        from listmason import providers as P
        jobs = {a.get("job") for a in P.load("apollo")["actions"].values()}
        self.assertLessEqual({"work_email", "phone", "linkedin_url", "company_linkedin", "best_contact", "person", "company"}, jobs)
        self.assertNotIn("personal_email", jobs)  # never seen to find one live, so it does not ship

    def test_error_path_in_a_200_is_an_error(self):
        r = self.run_cell(action="bad", trigger="x")
        self.assertEqual(r.status, ERROR)
        self.assertIn('"field":"name"', r.error)
        self.assertFalse(r.retryable)

    def test_a_verifier_from_a_file(self):
        from listmason.columns import verify
        cfg = {"provider": "checker", "cost_per_check": 0.002}
        self.assertEqual(verify.validate({**cfg, "email": "{{email}}"}, self.ctx), [])
        self.assertTrue(any("limit of 3" in p for p in verify.validate({**cfg, "email": "x", "workers": 5}, self.ctx)))
        good = verify.run({**cfg, "email": "good@acme.com"}, self.ctx)
        self.assertEqual((good.value, good.fields["role"], good.cost_usd), ("safe", "true", 0.002))
        self.assertEqual(verify.run({**cfg, "email": "all@acme.com"}, self.ctx).value, "risky")
        self.assertEqual(verify.run({**cfg, "email": "no@acme.com"}, self.ctx).value, "invalid")
        odd = verify.run({**cfg, "email": "odd@acme.com"}, self.ctx)
        self.assertEqual(odd.status, ERROR)   # a status the file does not map is never guessed
        self.assertIn("weird", odd.error)

    def test_unwrap_reads_json_packed_as_text(self):
        r = self.run_cell(action="packed", who="ann", cost_per_hit=0.01)
        self.assertEqual((r.status, r.value, r.fields, r.cost_usd), (OK, "ann@acme.com", {"size": "9"}, 0.01))
        miss = self.run_cell(action="packed", who="bob", cost_per_hit=0.01)
        self.assertEqual((miss.status, miss.cost_usd), (EMPTY, 0.0))

    def test_a_miss_sent_as_an_error_is_empty_and_other_errors_stay_errors(self):
        miss = self.run_cell(action="refuses", who="nobody", cost_per_hit=0.01)
        self.assertEqual((miss.status, miss.cost_usd), (EMPTY, 0.0))
        refused = self.run_cell(action="refuses", who="ann")
        self.assertEqual(refused.status, ERROR)
        self.assertIn("INSUFFICIENT_CREDITS", refused.error)

    def test_the_columns_own_name_is_never_sent_as_a_persons_name(self):
        r = self.run_cell(name="email", type="enrich", action="async", full_name="ann")
        self.assertEqual((r.value, SEEN[0]["body"]), ("ann@acme.com", {"name": "ann"}))
        self.assertEqual(self.run_cell(name="email", action="async").status, SKIPPED)
        bad = json.loads(json.dumps(P.load("test")))
        bad["actions"]["async"].update(inputs=["name"], json={"name": "{{name}}"})
        self.assertTrue(any("full_name" in p for p in P.problems(bad)))

    def test_validate(self):
        ok = {"provider": "test", "action": "domain", "domain": "{{website}}"}
        self.assertEqual(enrich.validate(ok, self.ctx), [])
        self.assertIn("unknown provider", enrich.validate({**ok, "provider": "nope"}, self.ctx)[0])
        self.assertIn("no action", enrich.validate({**ok, "action": "nope"}, self.ctx)[0])
        self.assertTrue(any("domain is required" in p for p in enrich.validate({**ok, "domain": ""}, self.ctx)))
        self.assertTrue(any("no API key" in p for p in enrich.validate(ok, Context(env={}))))
        self.assertTrue(any("unknown key 'domian'" in p for p in enrich.validate({**ok, "domian": "x"}, self.ctx)))
        self.assertTrue(any("limit of 4" in p for p in enrich.validate({**ok, "workers": 8}, self.ctx)))

    def test_a_run_with_a_waterfall(self):
        work = Path(self.tmp.name) / "job"
        work.mkdir(exist_ok=True)
        (work / "list.csv").write_text("email,website\na@acme.com,acme.com\nb@acme.com,nobody.com\n")
        (work / "job.toml").write_text(
            'name = "w"\n'
            '[[column]]\nname = "page"\ntype = "enrich"\nprovider = "test"\naction = "domain"\ndomain = "{{website}}"\n'
            '[[column]]\nname = "who"\ntype = "enrich"\nprovider = "test"\naction = "who"\nemail = "{{email}}"\n'
            'skip_if_filled = ["page"]\n')
        spec = specs.load(work / "job.toml")
        self.assertTrue(spec.columns[0]["_provider_sha"])
        table = tables.read(work / "list.csv")
        self.assertEqual(specs.check(spec, table, registry(), self.ctx), [])
        summary = runner.execute(spec, table, registry(), self.ctx, Cache(None), mode="run",
                                 out_root=work / "runs", quiet=True)
        cells = [json.loads(line) for line in Path(summary["output_csv"]).with_name("cells.jsonl").read_text().splitlines()]
        who = {c["row"]: c for c in cells if c["column"] == "who"}
        self.assertEqual(who[2]["status"], SKIPPED)      # the page was found, so no second call
        self.assertEqual(who[3]["status"], EMPTY)        # asked, and b@ has nobody
        self.assertIn("page_name", Path(summary["output_csv"]).read_text().splitlines()[0])


if __name__ == "__main__":
    unittest.main()
