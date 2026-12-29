"""Money and credits kept apart: each provider's credits have a count and a limit of their own."""

from __future__ import annotations

import contextlib
import io
import json
import os
import threading
import time
import types
import unittest
from unittest import mock

from listmason import app_server, cli, credits, providers as P, review, runner, spec as specs, spec_edit, table as tables
from listmason.cache import Cache, _digest, cell_key, old_key
from listmason.columns import registry
from listmason.columns.base import Context, Result
from tests.test_core import Workspace

EACH = 10
SPEC = """name = "job"
list = "list.csv"

[budget]
max_usd = 1.00   # AI only

[sample]
rows = 5

[[column]]
name = "mobile"
type = "enrich"
provider = "findymail"
action = "phone"
linkedin_url = "{{website}}"
"""


def lookups(finds=lambda i: True, dollars=0.0, wait=0.0):
    """An enrich column that asks nobody: site3.example is found when finds(3) says so."""
    lock, seen = threading.Lock(), types.SimpleNamespace(calls=0, found=0)

    def run(cfg, ctx):
        i = int("".join(c for c in cfg["linkedin_url"] if c.isdigit()))
        time.sleep(wait)
        hit = finds(i)
        with lock:
            seen.calls += 1
            seen.found += hit
        result = Result.ok(f"+1555{i:04d}", cost_usd=dollars) if hit else Result.empty(cost_usd=dollars)
        return credits.put(result, {"findymail": EACH if hit else 0})

    return run, seen


class Credits(Workspace):
    def setUp(self):
        super().setUp()
        environment = mock.patch.dict(os.environ, {"LISTMASON_HOME": str(self.dir / "home"), "FINDYMAIL_API_KEY": "made-up-key"})
        environment.start()
        self.addCleanup(environment.stop)

    def execute(self, limits=None, rows=20, finds=lambda i: True, dollars=0.0, wait=0.0, workers=8, text=SPEC, mode="run"):
        run, seen = lookups(finds, dollars, wait)
        spec = specs.load(self.write("job.toml", text + f"workers = {workers}\n"))
        with mock.patch.object(registry()["enrich"], "run", run):
            out = runner.execute(spec, tables.read(self.list_of(rows)), registry(), Context(env=dict(os.environ)), Cache(None),
                                 mode=mode, out_root=self.dir / "runs", quiet=True, credit_limits=limits)
        return out, seen

    def listmason(self, *args, finds=lambda i: True):
        run, seen = lookups(finds)
        out = io.StringIO()
        with mock.patch.object(registry()["enrich"], "run", run), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([*args, "--json"])
        return code, json.loads(out.getvalue()), seen

    # -- the run ----------------------------------------------------------------

    def test_a_run_never_passes_a_credit_limit(self):
        out, seen = self.execute({"findymail": 55}, wait=0.002)
        self.assertEqual((out["credits"], seen.found), ({"findymail": 50}, 5))
        self.assertEqual((out["status"], out["stopped_at"]), ("stopped_at_cost_cap", "findymail"))
        self.assertEqual(out["columns"][0]["not_run"], 15)
        self.assertEqual(out["cost_usd"], 0)

    def test_lookups_that_find_nothing_do_not_stop_a_run_near_its_limit(self):
        # Eight lookups at once could use 80, so near the limit they wait for each other; 18 of them miss.
        out, seen = self.execute({"findymail": 30}, finds=lambda i: i in (3, 19), wait=0.002)
        self.assertEqual((out["status"], out["credits"], seen.calls), ("complete", {"findymail": 20}, 20))

    def test_the_money_cap_does_not_hold_credits(self):
        out, _ = self.execute({}, text=SPEC.replace("max_usd = 1.00", "max_usd = 0"))
        self.assertEqual((out["status"], out["credits"]), ("complete", {"findymail": 200}))

    def test_a_sample_keeps_to_the_tables_own_limit(self):
        text = SPEC.replace("[sample]", "[budget.credits]\nfindymail = 20\n\n[sample]")
        out, _ = self.execute(text=text, mode="sample", workers=1)
        self.assertEqual((out["credits"], out["stopped_at"]), ({"findymail": 20}, "findymail"))

    def test_the_live_view_counts_credits(self):
        live = self.dir / "_live.jsonl"
        run, _ = lookups()
        spec = specs.load(self.write("job.toml", SPEC))
        with mock.patch.object(registry()["enrich"], "run", run):
            runner.execute(spec, tables.read(self.list_of(4)), registry(), Context(env=dict(os.environ)), Cache(None), mode="run",
                           out_root=self.dir / "runs", quiet=True, live=live, credit_limits={"findymail": 60})
        state = app_server.live_state(live)
        self.assertEqual((state["credits"], state["credit_limits"], state["credit_names"]),
                         ({"findymail": 40}, {"findymail": 60}, {"findymail": "Findymail"}))

    # -- the limit of a full run ------------------------------------------------

    def test_a_full_run_stops_a_fifth_above_its_sample(self):
        self.write("job.toml", SPEC), self.list_of(1000)
        code, sample, _ = self.listmason("sample", str(self.dir / "job.toml"), "--csv", str(self.dir / "list.csv"), finds=lambda i: i < 400)
        self.assertEqual((code, sample["credits"], sample["projected_full_credits"]), (0, {"findymail": 20}, {"findymail": 4000}))
        plan = app_server.full_plan(self.dir, "job")
        self.assertEqual([(c["name"], c["expected"], c["limit"], c["low"]) for c in plan["credits"]], [("Findymail", 4000, 4800, False)])
        # The list holds more than the sample said, so the run stops at the limit.
        code, full, _ = self.listmason("run", str(self.dir / "job.toml"), "--csv", str(self.dir / "list.csv"), finds=lambda i: True)
        self.assertEqual((code, full["credits"], full["stopped_at"]), (3, {"findymail": 4800}, "findymail"))

    def test_a_default_limit_leaves_room_for_a_few_finds_and_asks_no_more_than_the_list_could_use(self):
        columns = [{"name": "m", "type": "enrich", "provider": "findymail", "action": "phone"}]
        limit = lambda expected, rows: credits.plan(
            {"rows_in_list": rows, "projected_full_credits": {"findymail": expected}}, columns, registry(), rows, {})[0]["limit"]
        self.assertEqual((limit(0, 1000), limit(4800, 1000), limit(9500, 1000)), (100, 5760, 10000))

    def test_a_limit_under_the_projection_is_refused_and_a_higher_one_is_written(self):
        text = SPEC.replace("[sample]", "[budget.credits]\nfindymail = 150 # ours\n\n[sample]")
        self.write("job.toml", text), self.list_of(20)
        self.listmason("sample", str(self.dir / "job.toml"), "--csv", str(self.dir / "list.csv"))
        code, said, seen = self.listmason("run", str(self.dir / "job.toml"), "--csv", str(self.dir / "list.csv"))
        self.assertEqual((code, seen.calls), (1, 0))
        self.assertIn("200 Findymail credits", said["problems"][0])
        with mock.patch.object(app_server, "_start_job", lambda *a: {"state": "running"}):
            for bad in ({}, {"credits": {"findymail": 199}}, {"credits": {"findymail": float("nan")}}, {"credits": {"findymail": "x"}}):
                with self.assertRaises(review.ReviewError):
                    app_server.start_full(self.dir, "job", {"max_usd": 3, **bad})
                self.assertEqual((self.dir / "job.toml").read_text(encoding="utf-8"), text)  # nothing half written
            app_server.start_full(self.dir, "job", {"credits": {"findymail": 200}})
        self.assertEqual((self.dir / "job.toml").read_text(encoding="utf-8"), text.replace("150 # ours", "200 # ours"))
        self.assertTrue(app_server.full_plan(self.dir, "job")["ready"])  # the sample still counts

    def test_the_default_limit_is_not_written_into_the_table(self):
        self.write("job.toml", SPEC), self.list_of(20)
        self.listmason("sample", str(self.dir / "job.toml"), "--csv", str(self.dir / "list.csv"))
        with mock.patch.object(app_server, "_start_job", lambda *a: {"state": "running"}):
            app_server.start_full(self.dir, "job", {"max_usd": 1, "credits": {"findymail": 200}})
        self.assertEqual((self.dir / "job.toml").read_text(encoding="utf-8"), SPEC)

    def test_a_sample_from_before_credits_were_counted_is_asked_for_again(self):
        self.write("job.toml", SPEC), self.list_of(20)
        _, sample, _ = self.listmason("sample", str(self.dir / "job.toml"), "--csv", str(self.dir / "list.csv"))
        del sample["projected_full_credits"]
        (self.dir / "runs" / "job" / os.path.basename(sample["out_dir"]) / "summary.json").write_text(json.dumps(sample), encoding="utf-8")
        plan = app_server.full_plan(self.dir, "job")
        self.assertFalse(plan["ready"])
        self.assertIn("before ListMason counted credits", plan["reason"])
        code, said, _ = self.listmason("run", str(self.dir / "job.toml"), "--csv", str(self.dir / "list.csv"))
        self.assertEqual(code, 1)
        self.assertIn("before ListMason counted credits", said["problems"][0])

    # -- the spec ---------------------------------------------------------------

    def test_a_limit_goes_into_the_spec_without_touching_the_rest(self):
        path = self.write("job.toml", SPEC)
        before = specs.load(path)
        spec_edit.set_credit_limits(path, "job", {"findymail": 500, "debounce": 1000})
        after = specs.load(path)
        self.assertEqual((after.credit_limits, after.hash, after.max_usd), ({"findymail": 500, "debounce": 1000}, before.hash, 1.0))
        self.assertIn("max_usd = 1.00   # AI only", path.read_text(encoding="utf-8"))
        spec_edit.set_budget(path, "job", 2.0)
        self.assertEqual((specs.load(path).max_usd, specs.load(path).credit_limits), (2.0, after.credit_limits))

    def test_a_misspelt_provider_is_a_problem(self):
        spec = specs.load(self.write("job.toml", SPEC.replace("[sample]", "[budget.credits]\nfulenrich = 5\n\n[sample]")))
        found = specs.check(spec, tables.read(self.list_of(2)), registry(), Context(env=dict(os.environ)))
        self.assertTrue(any("fulenrich" in p for p in found), found)
        for bad in ("-1", "true", '"many"', "nan"):
            with self.assertRaises(specs.SpecError):
                specs.load(self.write("bad.toml", SPEC.replace("[sample]", f"[budget.credits]\nfindymail = {bad}\n\n[sample]")))

    # -- answers remembered from before -----------------------------------------

    def test_answers_from_before_are_found_and_counted_in_credits(self):
        cache = self.cache("cache.sqlite")
        priced = {"name": "c", "type": "verify", "email": "a@b.example", "cost_per_check": 0.0015}
        semantic = {"email": "a@b.example", "cost_per_check": 0.0015}
        cache.put(_digest("verify", semantic), "verify", Result.ok("safe", source="debounce", cost_usd=0.0015))
        unpriced = {k: v for k, v in priced.items() if k != "cost_per_check"}
        self.assertEqual(cell_key("verify", priced), cell_key("verify", unpriced))
        for column in (priced, unpriced):  # the price the app used to fill in is looked for either way
            hit = cache.get(old_key("verify", column))
            self.assertEqual(hit.value, "safe")
            counted = credits.recount(column, hit, registry())
            self.assertEqual((counted.cost_usd, credits.of(counted)), (0.0, {"debounce": 1}))

    def test_an_old_check_is_not_paid_for_again(self):
        text = SPEC[:SPEC.index("[[column]]")] + '[[column]]\nname = "ok"\ntype = "verify"\nemail = "{{Email}}"\n'
        spec, cache = specs.load(self.write("job.toml", text)), self.cache("cache.sqlite")
        cache.put(_digest("verify", {"email": "p0@example.com", "cost_per_check": 0.0015}), "verify",
                  Result.ok("safe", source="debounce", cost_usd=0.0015))
        asked = []
        with mock.patch.object(registry()["verify"], "run", lambda cfg, ctx: asked.append(cfg["email"]) or credits.put(Result.ok("safe"), {"debounce": 1})):
            out = runner.execute(spec, tables.read(self.list_of(2)), registry(), Context(env={}), cache, mode="sample",
                                 out_root=self.dir / "runs", quiet=True)
        self.assertEqual((asked, out["credits"], out["projected_full_credits"]), (["p1@example.com"], {"debounce": 1}, {"debounce": 2}))
        self.assertEqual(out["projected_full_cost_usd"], 0)

    def test_an_old_waterfall_is_recounted_from_what_each_step_said(self):
        column = {"name": "e", "type": "waterfall", "verify": "debounce", "steps": ["blitz.work_email", "hunter.email", "fullenrich.work_email"]}
        old = Result.ok("a@b.example", cost_usd=0.02, meta={"tried": ["Blitz: none", "Hunter: risky", "FullEnrich: safe"]})
        self.assertEqual(credits.of(credits.recount(column, old, registry())), {"hunter": 1, "debounce": 2, "fullenrich": 1})

    # -- the rates --------------------------------------------------------------

    def test_every_provider_paid_by_the_credit_has_a_rate_for_each_action(self):
        rates = credits._rates()
        paid = {n for n in P.names() if P.load(n).get("pricing") == "credits"}
        self.assertEqual(set(rates), paid | {"debounce"})
        for name in paid:
            actions = set(P.load(name)["actions"])
            self.assertLessEqual(set(rates[name]) - {"default", "unknown"}, actions, name)
            self.assertTrue("default" in rates[name] or actions <= set(rates[name]), name)
        self.assertEqual(credits.per_find(P.load("findymail"), "phone"), 10)
        self.assertEqual(credits.per_find(P.load("blitz"), "phone"), 0)  # a monthly plan
        self.assertEqual(credits.per_check("zerobounce", "unknown"), {})

    def test_no_provider_tells_people_to_put_credits_in_dollars(self):
        for name in P.names():
            self.assertNotIn("cost_per_hit", P.summary(P.load(name))["billing"], name)

    def test_how_a_column_is_paid_for(self):
        self.assertEqual([credits.pricing(c) for c in (
            {"type": "ai"}, {"type": "verify"}, {"type": "enrich", "provider": "blitz"}, {"type": "enrich", "provider": "loopster"},
            {"type": "waterfall", "steps": ["blitz.phone", {"use": "findymail.phone", "off": True}]})], ["", "credits", "plan", "free", "plan"])


if __name__ == "__main__":
    unittest.main()
