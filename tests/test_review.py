"""Review: a run goes out as a table, comes back with a person's decisions, and they stick."""

import contextlib
import csv
import io
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from listmason import cli, review
from listmason.columns.base import Result


def shout_type(suffix=""):
    """Upper-cases its text. `suffix` stands in for a changed prompt."""
    calls = []

    def run(cfg, ctx):
        calls.append(cfg["text"])
        text = cfg.get("text", "")
        return Result.skipped("empty text") if not text.strip() else Result.ok(text.upper() + suffix)

    return types.SimpleNamespace(TYPE="fake", DOC="text", DEFAULT_WORKERS=2, validate=lambda cfg, ctx: [],
                                 estimate=lambda cfg, n, ctx: 0.0, run=run, calls=calls)


SPEC = """
key = "email"

[sample]
rows = 4
review = true

[[column]]
name = "line"
type = "fake"
text = "{{company}} sells {{product}}"

[[column]]
name = "echo"
type = "fake"
text = "{{line}}"
"""


class ReviewFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        rows = "".join(f"p{i}@x.com,Co{i},thing{i}\n" for i in range(4))
        (self.dir / "list.csv").write_text("email,company,product\n" + rows, encoding="utf-8")
        (self.dir / "job.toml").write_text(SPEC, encoding="utf-8")
        self.module = shout_type()

    def listmason(self, *argv, module=None):
        out = io.StringIO()
        with mock.patch.object(cli, "load_registry", lambda: {"fake": module or self.module}), \
             mock.patch.dict(os.environ, {"LISTMASON_HOME": str(self.dir / "home")}), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([*argv, "--json"])
        return code, json.loads(out.getvalue())

    def job(self, command, **kw):
        return self.listmason(command, str(self.dir / "job.toml"), "--csv", str(self.dir / "list.csv"), **kw)

    def output(self, summary):
        with open(summary["output_csv"], encoding="utf-8") as handle:
            return list(csv.DictReader(handle))

    def reviewed_table(self, table, changes):
        """The exported table with `changes` applied: {row number: {header: value}}."""
        path = self.dir / "back.csv"
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(table["headers"])
            for row in table["rows"]:
                cells = dict(zip(table["headers"], row))
                cells.update(changes.get(cells["row"], {}))
                writer.writerow([cells[h] for h in table["headers"]])
        return str(path)

    def test_the_whole_trip(self):
        code, sample = self.job("sample")
        self.assertEqual(code, 0)
        run_dir = sample["out_dir"]

        # The spec asks for a review, so the full run waits.
        code, refused = self.job("run")
        self.assertEqual(code, 1)
        self.assertIn("needs the sample reviewed first", refused["problems"][0])

        code, table = self.listmason("review", "export", run_dir, "--show", "company")
        self.assertEqual(code, 0)
        self.assertEqual(table["headers"], ["row", "company", "line", "echo", "decision", "note"])
        self.assertEqual(table["rows"][0], ["2", "Co0", "CO0 SELLS THING0", "CO0 SELLS THING0", "", ""])
        self.assertNotIn("@x.com", json.dumps(table))  # the key never left

        back = self.reviewed_table(table, {
            "2": {"line": "Co0 sells the best thing", "decision": "Approve"},
            "3": {"decision": "reject", "note": "wrong product"},
            "4": {"decision": "ok"},
        })
        # Recorded without the owner's word: still not cleared.
        code, record = self.listmason("review", "apply", run_dir, back)
        self.assertEqual((code, record["verdict"]), (0, None))
        self.assertEqual((record["approved"], record["rejected"], record["undecided"]), (2, 1, 1))
        self.assertEqual(record["edits"], [{"row": "2", "column": "line", "was": "CO0 SELLS THING0",
                                            "now": "Co0 sells the best thing"}])
        self.assertEqual(record["notes"], [{"row": "3", "note": "wrong product"}])
        self.assertEqual(self.job("run")[0], 1)

        code, record = self.listmason("review", "apply", run_dir, back, "--verdict", "go", "--reviewer", "owner")
        self.assertEqual(record["verdict"], "go")
        code, full = self.job("run")
        self.assertEqual(code, 0)
        rows = self.output(full)
        # The edit replaced the cell, and the next column read the edited text.
        self.assertEqual((rows[0]["line"], rows[0]["echo"]), ("Co0 sells the best thing", "CO0 SELLS THE BEST THING"))
        # The rejected row is blank, and so is everything built on it.
        self.assertEqual((rows[1]["line"], rows[1]["echo"]), ("", ""))
        self.assertEqual((rows[2]["line"], rows[3]["line"]), ("CO2 SELLS THING2", "CO3 SELLS THING3"))
        self.assertEqual(full["columns"][0]["reviewed"], 2)
        self.assertEqual(json.loads((self.dir / "runs" / "job" / "overrides.json").read_text())["p0@x.com"]["line"]["kind"], "edit")

    def test_a_rejection_lapses_when_the_text_changes_but_an_edit_stays(self):
        _, sample = self.job("sample")
        _, table = self.listmason("review", "export", sample["out_dir"])
        back = self.reviewed_table(table, {"2": {"line": "my own words"}, "3": {"decision": "reject"}})
        self.listmason("review", "apply", sample["out_dir"], back, "--verdict", "go")

        # A changed prompt writes different text: same rows, a new spec, a new sample.
        changed = shout_type(suffix="!")
        (self.dir / "job.toml").write_text(SPEC.replace("sells {{product}}", "makes {{product}}"), encoding="utf-8")
        code, again = self.job("sample", module=changed)
        self.assertEqual(code, 0)
        rows = self.output(again)
        self.assertEqual(rows[0]["line"], "my own words")            # the reviewer's text survives
        self.assertEqual(rows[1]["line"], "CO1 MAKES THING1!")        # the rejection was of other text
        # ...and the new spec needs its own review before a full run.
        self.assertEqual(self.job("run", module=changed)[0], 1)

    def test_a_table_read_back_from_a_spreadsheet(self):
        _, sample = self.job("sample")
        _, table = self.listmason("review", "export", sample["out_dir"])
        rows = [list(r) for r in table["rows"]]
        rows[0][0] = "2.0"                      # a sheet may hand a number back like this
        rows[0][table["headers"].index("decision")] = "✓"
        rows.append(["", "", "", "", ""])        # and an empty line at the bottom
        path = self.dir / "from-sheet.json"
        path.write_text(json.dumps({"headers": table["headers"], "rows": rows}), encoding="utf-8")
        code, record = self.listmason("review", "apply", sample["out_dir"], str(path))
        self.assertEqual((code, record["approved"], record["undecided"], record["edits"]), (0, 1, 3, []))

    def test_plain_headings_go_out_and_come_back(self):
        _, sample = self.job("sample")
        code, table = self.listmason("review", "export", sample["out_dir"], "--show", "company",
                                  "--label", "line=What the model wrote", "--label", "decision=Your call",
                                  "--label", "row=No.")
        self.assertEqual(code, 0)
        self.assertEqual(table["headers"], ["No.", "company", "What the model wrote", "echo", "Your call", "note"])
        self.assertEqual(table["columns"], ["row", "company", "line", "echo", "decision", "note"])
        rows = [list(r) for r in table["rows"]]
        rows[0][2] = "my better line"
        rows[1][4] = "reject"
        path = self.dir / "labelled.json"
        path.write_text(json.dumps({"headers": table["headers"], "rows": rows}), encoding="utf-8")
        code, record = self.listmason("review", "apply", sample["out_dir"], str(path))
        self.assertEqual((code, record["rejected"]), (0, 1))
        self.assertEqual(record["edits"][0]["column"], "line")
        code, out = self.listmason("review", "export", sample["out_dir"], "--label", "line=echo")
        self.assertIn("must not repeat", out["problems"][0])
        code, out = self.listmason("review", "export", sample["out_dir"], "--label", "nope=X")
        self.assertIn("not in the table", out["problems"][0])

    def test_problems_are_listed_and_nothing_is_recorded(self):
        _, sample = self.job("sample")
        _, table = self.listmason("review", "export", sample["out_dir"])
        bad = self.reviewed_table(table, {"2": {"decision": "maybe"}, "3": {"row": "99"}})
        code, out = self.listmason("review", "apply", sample["out_dir"], bad)
        self.assertEqual(code, 1)
        self.assertIn('decision "maybe"', out["problems"][0])
        self.assertIn('row "99" is not in this run', out["problems"][0])
        self.assertFalse((Path(sample["out_dir"]) / "review.json").exists())
        self.assertIsNone(review.verdict_for(Path(sample["out_dir"])))

        no_row = self.dir / "norow.csv"
        no_row.write_text("line,decision\nx,approve\n", encoding="utf-8")
        code, out = self.listmason("review", "apply", sample["out_dir"], str(no_row))
        self.assertIn('no "row" column', out["problems"][0])
        code, out = self.listmason("review", "export", sample["out_dir"], "--show", "nope")
        self.assertIn("no such column", out["problems"][0])


if __name__ == "__main__":
    unittest.main()
