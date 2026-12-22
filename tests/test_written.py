"""Cells written outside a run: by an agent in a conversation, or by a person."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from listmason import app_server, cli


class Written(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        app_server.create_table(self.root, "leads", "leads.csv",
                                "email,company\nana@acme.com,Acme Inc.\nbo@beta.io,Beta LLC\ncy@gamma.co,Gamma\n")
        spec = self.root / "leads" / "leads.toml"
        spec.write_text(spec.read_text(encoding="utf-8")
                        + '\n[[column]]\nname = "company_clean"\ntype = "normalize"\ntext = "{{company}}"\n', encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {"LISTMASON_HOME": str(self.root / "home"), "LISTMASON_ROOT": str(self.root)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def listmason(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([*argv, "--json"])
        return code, json.loads(out.getvalue())

    def write(self, name, lines):
        path = self.root / name
        path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
        return str(path)

    def test_written_cells_show_in_a_run_with_who_wrote_them(self):
        code, out = self.listmason("cells", "write", "leads", "opener", "--by", "subagent (Opus 5.5)",
                                "--from", self.write("a.jsonl", [{"key": "Ana@Acme.com ", "value": "Saw your launch."}]))
        self.assertEqual((code, out["written"], out["column_made"]), (0, 1, True))
        code, run = self.listmason("run", "leads", "--skip-sample")
        self.assertEqual(code, 0)
        data = app_server.run_payload(self.root, "leads", Path(run["out_dir"]).name)
        cells = {r["inputs"]["email"]: r["cells"]["opener"] for r in data["rows"]}
        self.assertEqual((cells["ana@acme.com"]["value"], cells["ana@acme.com"]["source"]), ("Saw your launch.", "subagent (Opus 5.5)"))
        self.assertEqual(cells["bo@beta.io"]["status"], "skipped")

        # A rewrite wins, and shows on the next run with nothing cached.
        self.listmason("cells", "write", "leads", "opener",
                    "--from", self.write("b.jsonl", [{"key": "ana@acme.com", "value": "Better line.", "by": "Sam"}]))
        code, run = self.listmason("run", "leads", "--skip-sample")
        data = app_server.run_payload(self.root, "leads", Path(run["out_dir"]).name)
        cells = {r["inputs"]["email"]: r["cells"]["opener"] for r in data["rows"]}
        self.assertEqual((cells["ana@acme.com"]["value"], cells["ana@acme.com"]["source"]), ("Better line.", "Sam"))

    def test_keys_must_be_in_the_list_and_columns_must_be_written_ones(self):
        code, out = self.listmason("cells", "write", "leads", "opener",
                                "--from", self.write("c.jsonl", [{"key": "nobody@x.com", "value": "hi"}]))
        self.assertEqual(code, 1)
        self.assertIn("not in the list", out["problems"][0])
        code, out = self.listmason("cells", "write", "leads", "company_clean",
                                "--from", self.write("d.jsonl", [{"key": "ana@acme.com", "value": "x"}]))
        self.assertEqual(code, 1)
        self.assertIn("not a written one", out["problems"][0])


if __name__ == "__main__":
    unittest.main()
