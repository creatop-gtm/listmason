"""Duplicate rows: left out of runs by the columns the spec names, never deleted from the list."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from listmason import app_server, cli, spec_edit, table as tables

LIST = """email,company,website
Ana@Acme.com,Acme,https://www.acme.com/
bo@beta.io,Beta,beta.io

ana@acme.com ,Acme Again,acme.com
cy@gamma.co,Gamma,
,No Email,
,Also No Email,
bo@beta.io,Beta,http://beta.io
"""


class Dedupe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.list = self.root / "leads.csv"
        self.list.write_text(LIST, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_repeats_are_left_out_and_rows_keep_their_line(self):
        listed = tables.read(self.list)
        kept = tables.dedupe(listed, ["email"])
        # Rows are numbered as ListMason numbers them, blank lines skipped: rows 4 and 8
        # repeat rows 2 and 3, and rows with no email are never repeats.
        self.assertEqual(kept.lines, [2, 3, 5, 6, 7])
        self.assertEqual((kept.duplicates, len(kept.rows)), (2, 5))
        by_site = tables.dedupe(listed, ["website"])
        self.assertEqual(by_site.lines, [2, 3, 5, 6, 7])  # https://www.acme.com/ is acme.com
        self.assertEqual(tables.dedupe(listed, ["email", "company"]).duplicates, 1)
        with self.assertRaises(tables.TableError):
            tables.dedupe(listed, ["phone"])

    def test_a_run_leaves_them_out_and_says_so(self):
        out = io.StringIO()
        made = app_server.create_table(self.root, "leads", "leads.csv", LIST)
        spec = self.root / made["spec"]
        spec.write_text(spec.read_text(encoding="utf-8")
                        + '\n[[column]]\nname = "company_clean"\ntype = "normalize"\ntext = "{{company}}"\n',
                        encoding="utf-8")
        before = app_server.spec_payload(self.root, "leads")["spec_hash"]
        result = app_server.set_dedupe(self.root, "leads", ["email"])
        self.assertEqual((result["duplicates"], result["rows"]), (2, 5))
        info = app_server.spec_payload(self.root, "leads")
        self.assertNotEqual(info["spec_hash"], before)  # a new sample is needed
        self.assertEqual((info["dedupe"], info["duplicates"], info["list_rows"]), (["email"], 2, 5))
        self.assertIn('dedupe = ["email"]', spec.read_text(encoding="utf-8"))

        with mock.patch.dict(os.environ, {"LISTMASON_HOME": str(self.root / "home"), "LISTMASON_ROOT": str(self.root)}), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["run", "leads", "--skip-sample", "--json"])
        summary = json.loads(out.getvalue())
        self.assertEqual((code, summary["rows_processed"], summary["duplicates_left_out"]), (0, 5, 2))
        data = app_server.run_payload(self.root, "leads", Path(summary["out_dir"]).name)
        self.assertEqual([r["row"] for r in data["rows"]], [2, 3, 5, 6, 7])
        self.assertEqual(data["summary"]["duplicates_left_out"], 2)

        # Taking it away brings every row back.
        app_server.set_dedupe(self.root, "leads", [])
        self.assertNotIn("dedupe", spec.read_text(encoding="utf-8"))
        self.assertEqual(app_server.spec_payload(self.root, "leads")["list_rows"], 7)
        with self.assertRaises(app_server.ReviewError):
            app_server.set_dedupe(self.root, "leads", ["phone"])

    def test_a_key_that_repeats_runs_once_its_repeats_are_left_out(self):
        spec = self.root / "keyed.toml"
        spec.write_text('name = "keyed"\nkey = "email"\nlist = "leads.csv"\n\n[[column]]\nname = "company_clean"\n'
                        'type = "normalize"\ntext = "{{company}}"\n', encoding="utf-8")
        self.list.write_text("email,company\na@x.com,X\nA@x.com,X\nb@y.com,Y\n", encoding="utf-8")
        run = ["check", str(spec), "--json"]
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"LISTMASON_HOME": str(self.root / "home")}), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(run), 1)  # the key repeats
        spec_edit.set_dedupe(spec, "keyed", ["email"])
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"LISTMASON_HOME": str(self.root / "home")}), contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(run), 0)
        self.assertEqual(json.loads(out.getvalue())["rows"], 2)


if __name__ == "__main__":
    unittest.main()
