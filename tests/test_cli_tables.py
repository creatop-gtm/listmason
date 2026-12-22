"""Everything the app does to tables, from the command line, so an agent can do it too."""

import contextlib
import csv
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from listmason import app_server, cli, review


class Tables(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "tables"
        self.root.mkdir()
        self.list = Path(self.tmp.name) / "Leads Nov.csv"
        self.list.write_text("email,company\nana@acme.com,Acme Inc.\nbo@beta.io,Beta LLC\ncy@gamma.co,Gamma Corp\n",
                             encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def listmason(self, *argv):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"LISTMASON_HOME": str(Path(self.tmp.name) / "home"),
                                          "LISTMASON_ROOT": str(self.root)}), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([*argv, "--json"])
        return code, json.loads(out.getvalue())

    def make_table(self):
        self.assertEqual(self.listmason("folder", "new", "Vertical Software")[0], 0)
        code, made = self.listmason("table", "new", "Credit unions", "--csv", str(self.list), "--folder", "vertical-software")
        self.assertEqual((code, made["table"], made["rows"]), (0, "credit-unions", 3))
        spec = self.root / made["spec"]
        spec.write_text(spec.read_text(encoding="utf-8")
                        + '\n[[column]]\nname = "company_clean"\ntype = "normalize"\ntext = "{{company}}"\n',
                        encoding="utf-8")
        return spec

    def test_from_a_list_to_a_download_by_table_name(self):
        spec = self.make_table()
        code, listing = self.listmason("tables")
        folder = next(f for f in listing["folders"] if f["name"] == "vertical-software")
        self.assertEqual([t["name"] for t in folder["tables"]], ["credit-unions"])

        # The table's name stands for its spec, and its own list is used.
        code, sample = self.listmason("sample", "credit-unions")
        self.assertEqual((code, sample["mode"]), (0, "sample"))
        self.assertEqual(Path(sample["list_path"]).resolve().parent, spec.resolve().parent)
        code, refused = self.listmason("run", "credit-unions")
        self.assertEqual(code, 1)
        self.assertIn("verdict", refused["problems"][0])

        # The go is the owner's, so it needs their words, and keeps them.
        code, refused = self.listmason("go", "credit-unions", "--words", "  ")
        self.assertEqual(code, 1)
        code, go = self.listmason("go", "credit-unions", "--words", "Yes, run both", "--reviewer", "sam")
        self.assertEqual((code, go["verdict"], go["reviewer"], go["owner_words"]), (0, "go", "sam", "Yes, run both"))
        record = json.loads((Path(sample["out_dir"]) / review.RECORD).read_text(encoding="utf-8"))
        self.assertEqual(record["owner_words"], "Yes, run both")
        # A later edit in the app keeps the words with the go.
        app_server.save_review(self.root, "credit-unions", Path(sample["out_dir"]).name, {"row": 2, "note": "fine"})
        record = json.loads((Path(sample["out_dir"]) / review.RECORD).read_text(encoding="utf-8"))
        self.assertEqual((record["verdict"], record["owner_words"]), ("go", "Yes, run both"))

        code, full = self.listmason("run", "credit-unions")
        self.assertEqual((code, full["status"]), (0, "complete"))

        out = Path(self.tmp.name) / "for-instantly.csv"
        code, done = self.listmason("download", "credit-unions", "--out", str(out), "--columns", "email,company_clean")
        self.assertEqual((code, done["rows"], done["run"]), (0, 3, Path(full["out_dir"]).name))
        rows = list(csv.DictReader(io.StringIO(out.read_text(encoding="utf-8"))))
        self.assertEqual(rows[0], {"email": "ana@acme.com", "company_clean": "Acme"})

    def test_moving_and_refusals_come_back_as_problems(self):
        self.make_table()
        self.listmason("folder", "new", "kept")
        code, moved = self.listmason("table", "move", "credit-unions", "--to", "kept")
        self.assertEqual((code, moved["spec"]), (0, "kept/credit-unions/credit-unions.toml"))
        for argv in (("table", "move", "credit-unions", "--to", "nowhere"),
                     ("table", "new", "credit-unions", "--csv", str(self.list)),   # the name is taken
                     ("folder", "new", "kept"),
                     ("download", "credit-unions"),                                # no full run yet
                     ("go", "no-such-table", "--words", "yes"),
                     ("sample", "no-such-table")):
            code, out = self.listmason(*argv)
            self.assertEqual(code, 1, argv)
            self.assertTrue(out["problems"], argv)


if __name__ == "__main__":
    unittest.main()
