"""The runner, spec checks, templates, cache, and CLI, against a fake column type."""

import contextlib
import io
import json
import os
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from listmason import cli, runner, spec as specs, table as tables
from listmason.cache import Cache, cell_key
from listmason.columns.base import Context, Result
from listmason.template import Resolver, references, render


def fake_type(cost=0.0, behaviour=None):
    """A column type that upper-cases its `text` and records every call."""
    calls = []
    lock = threading.Lock()

    def run(cfg, ctx):
        with lock:
            calls.append(cfg)
        if behaviour:
            return behaviour(cfg)
        text = cfg.get("text", "")
        if not text.strip():
            return Result.skipped("empty text")
        return Result.ok(text.upper(), source="fake", cost_usd=cost,
                         fields={f: f"{f}:{text}" for f in cfg.get("fields", [])})

    module = types.SimpleNamespace(
        TYPE="fake", DOC="text: what to upper-case", DEFAULT_WORKERS=4,
        validate=lambda cfg, ctx: [] if "text" in cfg else ["text is required"],
        estimate=lambda cfg, n, ctx: cost * n, run=run, calls=calls,
    )
    return module


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def cache(self, name: str) -> Cache:
        """A cache closed before its folder goes: Windows does not delete an open file."""
        made = Cache(self.dir / name)
        self.addCleanup(made.close)
        return made

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def list_of(self, n=10):
        rows = "\n".join(f"p{i}@example.com,Company {i},site{i}.example" for i in range(n))
        return self.write("list.csv", "Email,Company Name,website\n" + rows + "\n")

    def run_spec(self, spec_text, module, csv_path=None, mode="run", cache=None, env=None, **kw):
        spec = specs.load(self.write("job.toml", spec_text))
        table = tables.read(csv_path or self.list_of())
        ctx = Context(pricing={}, env=env or {})
        registry = {"fake": module}
        self.assertEqual(specs.check(spec, table, registry, ctx), [])
        return runner.execute(spec, table, registry, ctx, cache or Cache(None), mode=mode,
                              out_root=self.dir / "runs", quiet=True, **kw)


class TemplateTests(unittest.TestCase):
    def test_loose_and_exact_matching(self):
        r = Resolver(["Email", "Company Name", "website"])
        self.assertEqual(r.resolve("company_name"), "Company Name")
        self.assertEqual(r.resolve("company name"), "Company Name")
        self.assertEqual(r.resolve("Website"), "website")
        self.assertIsNone(r.resolve("domain"))

    def test_ambiguous_headers_need_an_exact_match(self):
        r = Resolver(["Website", "website"])
        self.assertEqual(r.resolve("Website"), "Website")
        self.assertEqual(r.resolve("website"), "website")
        self.assertIsNone(r.resolve("WEBSITE"))

    def test_non_latin_headers_do_not_all_match_each_other(self):
        r = Resolver(["Фирма", "Société"])
        self.assertIsNone(r.resolve("Вебсайт"))
        self.assertEqual(r.resolve("фирма"), "Фирма")
        self.assertEqual(r.resolve("société"), "Société")

    def test_alternatives_take_the_first_non_empty(self):
        row = {"a": "", "b": "second"}
        self.assertEqual(render("x {{a|b}} y", lambda ref: row.get(ref, "")), "x second y")
        self.assertEqual(references({"u": "{{ a | b }}", "n": [{"k": "{{c}}"}]}), [["a", "b"], ["c"]])

    def test_a_backslash_makes_a_brace_literal(self):
        row = {"first_name": "Ada", "note": r"keep \{this}"}
        text = r"Hi \{{first_name}}, for {{first_name}}. Shape: \{first_name\}. {{note}}"
        self.assertEqual(render(text, lambda ref: row.get(ref, "")),
                         r"Hi {{first_name}}, for Ada. Shape: {first_name}. keep \{this}")
        self.assertEqual(references(text), [["first_name"], ["note"]])

    def test_values_are_not_rendered_twice(self):
        row = {"a": "{{b}}", "b": "leak"}
        self.assertEqual(render("{{a}}", lambda ref: row.get(ref, "")), "{{b}}")


class CheckTests(Workspace):
    def problems(self, spec_text, env=None):
        spec = specs.load(self.write("job.toml", spec_text))
        return specs.check(spec, tables.read(self.list_of()), {"fake": fake_type()},
                           Context(pricing={}, env=env or {}))

    def test_unknown_reference_is_a_problem(self):
        found = self.problems('[[column]]\nname="a"\ntype="fake"\ntext="{{nope}}"\n')
        self.assertEqual(len(found), 1)
        self.assertIn("matches no list header", found[0])

    def test_later_column_reads_earlier_one_but_not_the_reverse(self):
        good = '[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n[[column]]\nname="b"\ntype="fake"\ntext="{{a}}"\n'
        self.assertEqual(self.problems(good), [])
        bad = '[[column]]\nname="a"\ntype="fake"\ntext="{{b}}"\n[[column]]\nname="b"\ntype="fake"\ntext="x"\n'
        self.assertEqual(len(self.problems(bad)), 1)

    def test_collisions_bad_names_unknown_types_and_missing_env(self):
        self.assertIn("collides", self.problems('[[column]]\nname="company_name"\ntype="fake"\ntext="x"\n')[0])
        self.assertIn("lowercase", self.problems('[[column]]\nname="Bad Name"\ntype="fake"\ntext="x"\n')[0])
        self.assertIn("unknown type", self.problems('[[column]]\nname="a"\ntype="nope"\ntext="x"\n')[0])
        self.assertIn("not set", self.problems('[[column]]\nname="a"\ntype="fake"\ntext="{{env.MISSING}}"\n')[0])
        self.assertEqual(self.problems('[[column]]\nname="a"\ntype="fake"\ntext="{{env.K}}"\n', env={"K": "v"}), [])

    def test_malformed_templates_are_problems_but_json_in_a_prompt_is_not(self):
        self.assertIn("unbalanced", self.problems('[[column]]\nname="a"\ntype="fake"\ntext="hi {{website}"\n')[0])
        self.assertIn("single braces", self.problems('[[column]]\nname="a"\ntype="fake"\ntext="hi {website}"\n')[0])
        fine = """[[column]]\nname="a"\ntype="fake"\ntext='Return {"sells": "x"} for {{email}} and {anything}'\n"""
        self.assertEqual(self.problems(fine), [])
        escaped = """[[column]]\nname="a"\ntype="fake"\ntext='Starts with Hi \\{{first_name}} or \\{email\\}'\n"""
        self.assertEqual(self.problems(escaped), [])

    def test_bad_pricing_table_is_a_spec_error(self):
        with self.assertRaises(specs.SpecError):
            specs.load(self.write("p.toml", 'pricing = "x"\n[[column]]\nname="a"\ntype="fake"\ntext="x"\n'))

    def test_column_type_validation_is_reported(self):
        self.assertIn("text is required", self.problems('[[column]]\nname="a"\ntype="fake"\n')[0])

    def test_spec_hash_tracks_columns_not_budget(self):
        a = specs.load(self.write("a.toml", '[budget]\nmax_usd=1\n[[column]]\nname="a"\ntype="fake"\ntext="x"\n'))
        b = specs.load(self.write("b.toml", '[budget]\nmax_usd=9\n[[column]]\nname="a"\ntype="fake"\ntext="x"\n'))
        c = specs.load(self.write("c.toml", '[[column]]\nname="a"\ntype="fake"\ntext="y"\n'))
        self.assertEqual(a.hash, b.hash)
        self.assertNotEqual(a.hash, c.hash)


class IncludeTests(Workspace):
    BRIEF = 'Start after "Hi {{first_name}}," and return {"opener": "..."}.\nNever write {company} or \\{escaped}.\n'

    def spec_with(self, text_value, brief=None):
        (self.dir / "prompts").mkdir(exist_ok=True)
        (self.dir / "prompts" / "brief.md").write_text(self.BRIEF if brief is None else brief, encoding="utf-8")
        return self.write("job.toml", "[[column]]\nname='a'\ntype='fake'\ntext='''" + text_value + "'''\n")

    def test_file_text_arrives_exactly_as_written_and_is_never_a_template(self):
        path = self.spec_with("Rules:\n{{file:prompts/brief.md}}\n\nFor {{company name}}.")
        spec = specs.load(path)
        table = tables.read(self.list_of(3))
        module = fake_type()
        self.assertEqual(specs.check(spec, table, {"fake": module}, Context()), [])
        summary = runner.execute(spec, table, {"fake": module}, Context(), Cache(None), mode="run",
                                 out_root=self.dir / "runs", quiet=True)
        sent = sorted(c["text"] for c in module.calls)[0]
        self.assertEqual(sent, "Rules:\n" + self.BRIEF.rstrip("\n") + "\n\nFor Company 0.")
        self.assertEqual(spec.includes.keys(), {"prompts/brief.md"})
        self.assertEqual(summary["includes"], ["prompts/brief.md"])
        resolved = json.loads((Path(summary["out_dir"]) / "spec.resolved.json").read_text(encoding="utf-8"))
        self.assertIn("first_name", resolved["columns"][0]["text"])

    def test_editing_the_file_changes_the_hash_and_misses_the_cache(self):
        cache = Cache(self.dir / "c.sqlite")
        module = fake_type(cost=0.01)

        def go(brief):
            spec = specs.load(self.spec_with("{{file:prompts/brief.md}} {{email}}", brief))
            runner.execute(spec, tables.read(self.list_of(3)), {"fake": module}, Context(), cache,
                           mode="run", out_root=self.dir / "runs", quiet=True)
            return spec.hash

        first = go("version one")
        self.assertEqual(go("version one"), first)
        self.assertEqual(len(module.calls), 3)          # the second run came from the cache
        self.assertNotEqual(go("version two"), first)
        self.assertEqual(len(module.calls), 6)
        cache.close()

    def test_problems_are_spec_errors_that_name_the_file(self):
        (self.dir / "prompts").mkdir(exist_ok=True)
        (self.dir / "prompts" / "big.md").write_text("x" * 200_001, encoding="utf-8")
        (self.dir / "prompts" / "bin.md").write_bytes(b"\xff\xfe\x00bad")
        for value, needle in (("{{file:prompts/missing.md}}", "no such file"),
                              ("{{file:prompts}}", "folder"),
                              ("{{file:prompts/big.md}}", "over the"),
                              ("{{file:prompts/bin.md}}", "not a UTF-8")):
            with self.assertRaises(specs.SpecError) as caught:
                specs.load(self.spec_with(value))
            self.assertIn(needle, str(caught.exception))

    def test_an_escaped_file_reference_stays_text(self):
        spec = specs.load(self.spec_with("Write \\{{file:prompts/brief.md}} literally"))
        self.assertEqual(spec.includes, {})
        self.assertEqual(render(spec.columns[0]["text"], lambda ref: "X"), "Write {{file:prompts/brief.md}} literally")

    def test_absolute_paths_work(self):
        self.spec_with("x")
        spec = specs.load(self.write(
            "abs.toml", "[[column]]\nname='a'\ntype='fake'\ntext='{{file:" + str(self.dir) + "/prompts/brief.md}}'\n"))
        self.assertEqual(len(spec.includes), 1)


class TableTests(Workspace):
    def test_duplicate_keys_halt(self):
        path = self.write("dupes.csv", "email,name\na@x.com,A\nA@x.com,B\n")
        with self.assertRaises(tables.TableError) as caught:
            tables.row_keys(tables.read(path), "email")
        self.assertIn("not unique", str(caught.exception))

    def test_a_list_that_is_not_utf8_is_a_clear_problem(self):
        path = self.dir / "latin.csv"
        path.write_bytes("email,name\na@x.com,Jos\xe9\n".encode("latin-1"))
        with self.assertRaises(tables.TableError) as caught:
            tables.read(path)
        self.assertIn("not UTF-8", str(caught.exception))

    def test_very_long_cells_can_be_read_back(self):
        path = self.write("long.csv", "email,page\na@x.com," + "x" * 200_000 + "\n")
        self.assertEqual(len(tables.read(path).rows[0]["page"]), 200_000)

    def test_bom_and_blank_rows(self):
        path = self.dir / "bom.csv"
        path.write_bytes("﻿email,name\na@x.com,A\n,\n".encode("utf-8"))
        table = tables.read(path)
        self.assertEqual(table.headers, ["email", "name"])
        self.assertEqual(len(table.rows), 1)


class RunnerTests(Workspace):
    SPEC = ('key = "email"\n[[column]]\nname="shout"\ntype="fake"\ntext="{{company name}}"\nfields=["x"]\n'
            '[[column]]\nname="again"\ntype="fake"\ntext="{{shout}}"\nkeep=false\n')

    def output(self, summary):
        import csv
        with open(summary["output_csv"], newline="", encoding="utf-8") as handle:
            return list(csv.DictReader(handle))

    def test_columns_chain_fields_land_and_keep_false_is_left_out(self):
        summary = self.run_spec(self.SPEC, fake_type())
        rows = self.output(summary)
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[3]["shout"], "COMPANY 3")
        self.assertEqual(rows[3]["shout_x"], "x:Company 3")
        self.assertNotIn("again", rows[0])
        self.assertEqual(summary["new_columns"], ["shout", "shout_x"])
        self.assertEqual(summary["columns"][1]["ok"], 10)  # ran even though not kept

    def test_each_row_gets_its_own_value(self):
        # The old bug: every row received the research for one company.
        rows = self.output(self.run_spec(self.SPEC, fake_type()))
        self.assertEqual(len({r["shout"] for r in rows}), 10)

    def test_second_run_is_free_and_refresh_recomputes(self):
        cache = Cache(self.dir / "cache.sqlite")
        module = fake_type(cost=0.01)
        spec = '[budget]\nmax_usd=5\n[[column]]\nname="shout"\ntype="fake"\ntext="{{email}}"\n'
        first = self.run_spec(spec, module, cache=cache)
        second = self.run_spec(spec, module, cache=cache)
        self.assertAlmostEqual(first["cost_usd"], 0.10)
        self.assertEqual(second["cost_usd"], 0)
        self.assertEqual(second["columns"][0]["cached"], 10)
        self.assertEqual(len(module.calls), 10)
        # A cached run still projects the real cost of the list.
        self.assertAlmostEqual(second["projected_full_cost_usd"], 0.10)
        third = self.run_spec(spec, module, cache=cache, refresh={"shout"})
        self.assertAlmostEqual(third["cost_usd"], 0.10)
        cache.close()

    def test_picked_rows_are_asked_again_and_never_count_as_the_sample(self):
        cache = Cache(self.dir / "cache.sqlite")
        module = fake_type(cost=0.01)
        spec = '[budget]\nmax_usd=5\n[[column]]\nname="shout"\ntype="fake"\ntext="{{email}}"\n'
        sample = self.run_spec(spec, module, cache=cache, mode="sample")
        # Rows by the numbers the output shows: the header is line 1, so row 3 is the second person.
        again = self.run_spec(spec, module, cache=cache, mode="sample", only_rows=[7, 3], refresh={"shout"})
        self.assertEqual((again["rows_processed"], again["picked_rows"]), (2, True))
        self.assertAlmostEqual(again["cost_usd"], 0.02)  # asked afresh, not read from the cache
        self.assertEqual([r["Email"] for r in self.output(again)], ["p1@example.com", "p5@example.com"])
        # Without the refresh the same rows cost nothing: only the named column is asked again.
        free = self.run_spec(spec, module, cache=cache, mode="sample", only_rows=[3, 7])
        self.assertEqual(free["cost_usd"], 0)
        found = runner.find_sample(self.dir / "runs", sample["spec_hash"], sample["list_sha256"])
        self.assertEqual(found["rows_processed"], 10)  # the real sample, never the two picked rows
        self.assertFalse(sample["picked_rows"])
        cache.close()

    def test_cost_cap_stops_the_run(self):
        module = fake_type(cost=0.10)
        spec = ('[budget]\nmax_usd=0.25\n[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\nworkers=1\n'
                '[[column]]\nname="b"\ntype="fake"\ntext="{{a}}"\n')
        summary = self.run_spec(spec, module)
        self.assertEqual(summary["status"], "stopped_at_cost_cap")
        self.assertEqual(summary["columns"][0]["ok"], 3)
        self.assertEqual(summary["columns"][0]["not_run"], 7)
        self.assertEqual(summary["columns"][1]["not_run"], 10)
        self.assertLessEqual(summary["cost_usd"], 0.30 + 1e-9)

    def test_cut_off_cells_are_counted(self):
        def cut(cfg):
            return Result.ok("half a sent", meta={"truncated": cfg["text"].startswith("p1@")})
        summary = self.run_spec('[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n', fake_type(behaviour=cut))
        self.assertEqual(summary["columns"][0]["truncated"], 1)
        self.assertEqual(summary["columns"][0]["ok"], 10)

    def test_free_columns_ignore_a_zero_cap(self):
        summary = self.run_spec('[budget]\nmax_usd=0\n[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n', fake_type())
        self.assertEqual(summary["status"], "complete")
        self.assertEqual(summary["columns"][0]["ok"], 10)

    def test_skip_if_empty(self):
        path = self.write("gaps.csv", "email,website\na@x.com,a.com\nb@x.com,\n")
        module = fake_type()
        spec = '[[column]]\nname="a"\ntype="fake"\ntext="hello"\nskip_if_empty=["website"]\n'
        summary = self.run_spec(spec, module, csv_path=path)
        self.assertEqual((summary["columns"][0]["ok"], summary["columns"][0]["skipped"]), (1, 1))
        self.assertEqual(len(module.calls), 1)

    def test_a_crashing_column_type_becomes_errors_not_a_crash(self):
        def explode(cfg):
            raise RuntimeError("boom")
        summary = self.run_spec('[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n', fake_type(behaviour=explode))
        self.assertEqual(summary["columns"][0]["error"], 10)
        self.assertEqual(summary["columns"][0]["top_errors"][0]["count"], 10)

    def test_errors_are_never_cached_whichever_kind(self):
        # A wrong API key once cached a 401 for every row; fixing the key changed nothing.
        cache = Cache(self.dir / "cache.sqlite")
        spec = '[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n'
        for retryable in (True, False):
            module = fake_type(behaviour=lambda cfg, r=retryable: Result.fail("401", retryable=r))
            self.run_spec(spec, module, cache=cache)
            self.run_spec(spec, module, cache=cache)
            self.assertEqual(len(module.calls), 20)
        fixed = fake_type()
        self.assertEqual(self.run_spec(spec, fixed, cache=cache)["columns"][0]["ok"], 10)
        cache.close()

    def test_identical_cells_are_computed_and_paid_for_once(self):
        path = self.write("same.csv", "email,country\n" + "".join(f"p{i}@x.com,France\n" for i in range(10)))
        module = fake_type(cost=0.01)
        spec = '[budget]\nmax_usd=5\n[[column]]\nname="a"\ntype="fake"\ntext="{{country}}"\nworkers=5\n'
        summary = self.run_spec(spec, module, csv_path=path)
        self.assertEqual(len(module.calls), 1)
        self.assertAlmostEqual(summary["cost_usd"], 0.01)
        self.assertEqual(summary["columns"][0]["ok"], 10)
        self.assertEqual({r["a"] for r in self.output(summary)}, {"FRANCE"})
        # cache = false means every row really is computed
        loud = fake_type(cost=0.01)
        self.run_spec(spec.replace('workers=5', 'cache=false'), loud, csv_path=path)
        self.assertEqual(len(loud.calls), 10)

    def test_unset_env_alternative_does_not_freeze_the_cache_key(self):
        # {{env.X|country}} with X unset: every row once shared the first row's answer.
        path = self.write("c.csv", "email,country\na@x.com,France\nb@x.com,Japan\nc@x.com,Brazil\n")
        spec = '[[column]]\nname="a"\ntype="fake"\ntext="{{env.REGION|country}}"\n'
        rows = self.output(self.run_spec(spec, fake_type(), csv_path=path, cache=self.cache("c.sqlite")))
        self.assertEqual([r["a"] for r in rows], ["FRANCE", "JAPAN", "BRAZIL"])

    def test_a_column_type_cannot_leak_a_secret(self):
        def leaky(cfg):
            return Result.fail(f"401 for {cfg['token']}", source=f"https://x/y?k={cfg['token']}",
                               meta={"echo": [cfg["token"]]})
        spec = '[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\ntoken="{{env.SECRET}}"\n'
        summary = self.run_spec(spec, fake_type(behaviour=leaky), env={"SECRET": "s3cr3t/value+1"},
                                cache=self.cache("leak.sqlite"))
        for path in list(Path(summary["out_dir"]).iterdir()) + [self.dir / "leak.sqlite"]:
            self.assertNotIn(b"s3cr3t", path.read_bytes(), path.name)
        self.assertIn("***", summary["columns"][0]["top_errors"][0]["error"])
        self.assertEqual(summary["status"], "failing")
        self.assertEqual(summary["failing_columns"], ["a"])

    def test_secrets_reach_the_column_but_not_the_cache_key_or_the_logs(self):
        module = fake_type()
        spec = '[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\ntoken="Bearer {{env.SECRET}}"\n'
        summary = self.run_spec(spec, module, env={"SECRET": "s3cr3t-value"})
        self.assertEqual(module.calls[0]["token"], "Bearer s3cr3t-value")
        column = {"name": "a", "type": "fake", "text": "x", "token": "Bearer {{env.SECRET}}"}
        self.assertEqual(cell_key("fake", column), cell_key("fake", dict(column, name="renamed", workers=9)))
        for path in Path(summary["out_dir"]).iterdir():
            self.assertNotIn("s3cr3t-value", path.read_text(encoding="utf-8"), path.name)

    def test_sample_is_spread_across_the_list(self):
        self.assertEqual(runner.sample_indexes(100, 5), [0, 25, 50, 74, 99])
        self.assertEqual(runner.sample_indexes(3, 25), [0, 1, 2])
        summary = self.run_spec('[sample]\nrows=4\n[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n',
                                fake_type(), mode="sample")
        self.assertEqual(summary["rows_processed"], 4)
        self.assertEqual([r["Email"] for r in self.output(summary)],
                         ["p0@example.com", "p3@example.com", "p6@example.com", "p9@example.com"])


class CliTests(Workspace):
    def invoke(self, *argv):
        out = io.StringIO()
        with mock.patch.object(cli, "load_registry", lambda: {"fake": fake_type(cost=0.01)}), \
             mock.patch.dict(os.environ, {"LISTMASON_HOME": str(self.dir / "home")}), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def test_only_rows_runs_those_rows_and_refuses_rows_the_list_lacks(self):
        csv_path = str(self.list_of())
        spec = str(self.write("job.toml", '[budget]\nmax_usd=1\n[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n'))
        code, out = self.invoke("sample", spec, "--csv", csv_path, "--json", "--only-rows", "3,99")
        self.assertEqual(code, 1)
        self.assertIn("99", out)
        code, out = self.invoke("sample", spec, "--csv", csv_path, "--json", "--only-rows", "three")
        self.assertEqual(code, 1)
        code, out = self.invoke("sample", spec, "--csv", csv_path, "--json", "--only-rows", "3,7", "--refresh", "a")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["rows_processed"], 2)
        # Two picked rows are not the sample a full run asks for.
        code, out = self.invoke("run", spec, "--csv", csv_path, "--json")
        self.assertEqual(code, 1)

    def test_run_needs_a_sample_of_the_same_spec(self):
        csv_path = str(self.list_of())
        spec = str(self.write("job.toml", '[budget]\nmax_usd=1\n[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n'))
        code, out = self.invoke("run", spec, "--csv", csv_path, "--json")
        self.assertEqual(code, 1)
        self.assertIn("no sample", json.loads(out)["problems"][0])

        code, out = self.invoke("sample", spec, "--csv", csv_path, "-n", "3", "--json")
        self.assertEqual(code, 0)
        sample = json.loads(out)
        self.assertEqual(sample["rows_processed"], 3)
        self.assertAlmostEqual(sample["projected_full_cost_usd"], 0.10)

        code, out = self.invoke("run", spec, "--csv", csv_path, "--json")
        self.assertEqual(code, 0)
        full = json.loads(out)
        self.assertEqual(full["rows_processed"], 10)
        self.assertAlmostEqual(full["cost_usd"], 0.07)  # three rows came from the sample's cache

        # Changing the column invalidates the sample.
        self.write("job.toml", '[budget]\nmax_usd=1\n[[column]]\nname="a"\ntype="fake"\ntext="{{website}}"\n')
        code, _ = self.invoke("run", spec, "--csv", csv_path, "--json")
        self.assertEqual(code, 1)

    def test_run_refuses_when_the_sample_projects_over_the_cap(self):
        csv_path = str(self.list_of())
        spec = str(self.write("job.toml", '[budget]\nmax_usd=0.05\n[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n'))
        self.assertEqual(self.invoke("sample", spec, "--csv", csv_path, "-n", "2", "--json")[0], 0)
        code, out = self.invoke("run", spec, "--csv", csv_path, "--json")
        self.assertEqual(code, 1)
        self.assertIn("above the $0.05 cap", json.loads(out)["problems"][0])

    def test_a_sample_vouches_only_for_its_own_list_and_only_if_it_has_rows(self):
        csv_path = str(self.list_of())
        spec = str(self.write("job.toml", '[budget]\nmax_usd=1\n[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n'))
        code, out = self.invoke("sample", spec, "--csv", csv_path, "-n", "-1", "--json")
        self.assertEqual(code, 1)
        self.assertIn("at least 1", json.loads(out)["problems"][0])
        self.assertEqual(self.invoke("sample", spec, "--csv", csv_path, "-n", "2", "--json")[0], 0)
        other = str(self.write("other.csv", "Email,Company Name,website\nz@example.com,Z,z.example\n"))
        code, out = self.invoke("run", spec, "--csv", other, "--json")
        self.assertEqual(code, 1)
        self.assertIn("this exact list", json.loads(out)["problems"][0])

    def test_a_failing_sample_blocks_the_run_and_exits_4(self):
        csv_path = str(self.list_of())
        spec = str(self.write("job.toml", '[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n'))
        broken = fake_type(behaviour=lambda cfg: Result.fail("401 unauthorised", retryable=False))
        out = io.StringIO()
        with mock.patch.object(cli, "load_registry", lambda: {"fake": broken}), \
             mock.patch.dict(os.environ, {"LISTMASON_HOME": str(self.dir / "home")}), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["sample", spec, "--csv", csv_path, "-n", "3", "--json"]), 4)
            out.truncate(0), out.seek(0)
            self.assertEqual(cli.main(["run", spec, "--csv", csv_path, "--json"]), 1)
        self.assertIn("failed on most rows", json.loads(out.getvalue())["problems"][0])

    def test_unexpected_crashes_come_back_as_a_problem_not_a_traceback(self):
        csv_path = str(self.list_of())
        spec = str(self.write("job.toml", '[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n'))
        with mock.patch.object(runner, "execute", side_effect=RuntimeError("disk on fire")):
            code, out = self.invoke("sample", spec, "--csv", csv_path, "--json")
        self.assertEqual(code, 1)
        self.assertIn("disk on fire", json.loads(out)["problems"][0])

    def test_check_and_show(self):
        csv_path = str(self.list_of())
        spec = str(self.write("job.toml", '[[column]]\nname="a"\ntype="fake"\ntext="{{email}}"\n'))
        code, out = self.invoke("check", spec, "--csv", csv_path, "--json")
        self.assertEqual((code, json.loads(out)["sampled"]), (0, False))
        _, out = self.invoke("sample", spec, "--csv", csv_path, "-n", "2", "--json")
        code, shown = self.invoke("show", json.loads(out)["out_dir"])
        self.assertEqual(code, 0)
        self.assertIn("| Email | a |", shown)
        self.assertIn("P0@EXAMPLE.COM", shown)

    def test_problems_exit_1_with_a_list(self):
        csv_path = str(self.list_of())
        spec = str(self.write("job.toml", '[[column]]\nname="a"\ntype="fake"\ntext="{{nope}}"\n'))
        code, out = self.invoke("check", spec, "--csv", csv_path, "--json")
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out)["ok"])


if __name__ == "__main__":
    unittest.main()
