"""The review page: one HTML file holding a run, safe to open and complete to read."""

import contextlib
import io
import json
import os
import re
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from listmason import cli
from listmason.columns.base import Result

NASTY = 'Reaching CTOs is hard.</script><script>alert("x")</script>   & <b>bold</b>'


def writer_type():
    def run(cfg, ctx):
        text = cfg.get("text", "")
        if "skip" in text:
            return Result.empty()
        return Result.ok(NASTY if "nasty" in text else "Draft for " + text, meta={"truncated": "cut" in text})
    return types.SimpleNamespace(TYPE="fake", DOC="text", DEFAULT_WORKERS=2, validate=lambda cfg, ctx: [],
                                 estimate=lambda cfg, n, ctx: 0.0, run=run)


class ReviewPage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / "list.csv").write_text(
            "email,company,kind\na@x.com,Alpha,plain\nb@x.com,Beta,nasty\nc@x.com,Gamma,skip\nd@x.com,Delta,cut\n",
            encoding="utf-8")
        (self.dir / "rules.md").write_text("## The job\n\nWrite one line about {{first_name}}.\n\nRules:\n- Be specific\n",
                                           encoding="utf-8")
        (self.dir / "job.toml").write_text(
            'key = "email"\n[sample]\nrows = 4\n'
            '[[column]]\nname = "hidden"\ntype = "fake"\ntext = "{{company}}"\nkeep = false\n'
            '[[column]]\nname = "draft"\ntype = "fake"\ntext = "{{kind}}"\nsystem = "{{file:rules.md}}"\n'
            'token = "{{env.SECRET_TOKEN}}"\n', encoding="utf-8")

    def listmason(self, *argv):
        out = io.StringIO()
        with mock.patch.object(cli, "load_registry", lambda: {"fake": writer_type()}), \
             mock.patch.dict(os.environ, {"LISTMASON_HOME": str(self.dir / "home"), "SECRET_TOKEN": "tok-s3cr3t-999"}), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([*argv, "--json"])
        return code, json.loads(out.getvalue())

    def page(self, *extra):
        _, sample = self.listmason("sample", str(self.dir / "job.toml"), "--csv", str(self.dir / "list.csv"))
        code, out = self.listmason("review", "page", sample["out_dir"], *extra)
        return code, out, sample

    def data(self, html):
        blob = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S).group(1)
        return json.loads(blob)

    def test_the_page_holds_the_whole_run_and_the_prompts(self):
        code, out, sample = self.page("--show", "company", "--label", "draft=The opener", "--label", "company=Company")
        self.assertEqual(code, 0)
        html = Path(out["page"]).read_text(encoding="utf-8")
        data = self.data(html)
        self.assertEqual([s["name"] for s in data["steps"]], ["hidden", "draft"])
        self.assertEqual((data["steps"][0]["kept"], data["steps"][1]["label"]), (False, "The opener"))
        self.assertEqual(data["edit"], ["draft"])                       # the last kept column, by default
        self.assertEqual(data["show"], [{"name": "company", "label": "Company"}])
        # The included file is shown as written, braces and all, and never as a template.
        system = next(t for t in data["steps"][1]["texts"] if t["title"] == "system")
        self.assertIn("Write one line about {{first_name}}.", system["text"])
        rows = {r["context"]["company"]: r for r in data["rows"]}
        self.assertEqual(rows["Alpha"]["cells"]["draft"]["value"], "Draft for plain")
        self.assertEqual(rows["Alpha"]["cells"]["hidden"]["value"], "Draft for Alpha")   # hidden steps are readable too
        self.assertEqual(rows["Gamma"]["cells"]["draft"]["status"], "empty")
        self.assertTrue(rows["Delta"]["cells"]["draft"]["truncated"])
        self.assertEqual(data["rows"][0]["row"], 2)

    def test_run_text_cannot_break_out_of_the_page(self):
        _, out, _ = self.page()
        html = Path(out["page"]).read_text(encoding="utf-8")
        self.assertEqual(html.count("<script"), 2)                      # the data block and the page's own code
        self.assertNotIn('<script>alert', html)
        self.assertNotIn(" ", html)
        rows = self.data(html)["rows"]
        self.assertEqual(rows[1]["cells"]["draft"]["value"], NASTY)     # and the text survives intact

    def test_no_secret_reaches_the_page(self):
        _, out, _ = self.page()
        html = Path(out["page"]).read_text(encoding="utf-8")
        self.assertNotIn("tok-s3cr3t-999", html)
        self.assertIn("{{env.SECRET_TOKEN}}", html)

    def test_what_the_page_saves_is_what_apply_reads(self):
        _, out, sample = self.page()
        data = self.data(Path(out["page"]).read_text(encoding="utf-8"))
        # The table the page's Save button builds: row, the editable columns, decision, note.
        headers = [data["headers"]["row"], *data["edit"], data["headers"]["decision"], data["headers"]["note"]]
        rows = [[str(r["row"]), r["cells"]["draft"]["value"], "", ""] for r in data["rows"]]
        rows[0][1], rows[0][2] = "My own line", "approve"
        rows[2][2], rows[2][3] = "reject", "nothing to say about them"
        saved = self.dir / "reviewed.json"
        saved.write_text(json.dumps({"headers": headers, "rows": rows, "run": data["run"]}), encoding="utf-8")
        code, record = self.listmason("review", "apply", sample["out_dir"], str(saved))
        self.assertEqual((code, record["approved"], record["rejected"], record["undecided"]), (0, 1, 1, 2))
        self.assertEqual(record["edits"], [{"row": "2", "column": "draft", "was": "Draft for plain", "now": "My own line"}])

    def test_bad_columns_are_problems(self):
        code, out, _ = self.page("--show", "nope")
        self.assertIn("not in the list", out["problems"][0])
        code, out, _ = self.page("--edit", "company")
        self.assertIn("did not produce", out["problems"][0])


if __name__ == "__main__":
    unittest.main()
