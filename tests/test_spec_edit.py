"""Editing a spec's columns from the app: one block at a time, checked before it is kept."""

import tempfile
import tomllib
import unittest
from pathlib import Path

from listmason import spec_edit

SPEC = """# A comment at the top that must survive.
name = "names"
key = "email"

[budget]
max_usd = 0.10   # a comment on the budget

[[column]]
name = "clean"
type = "normalize"
text = "{{company}}"

[[column]]
# A comment inside the second column.
name = "line"
type = "check"
text = "{{clean}}"
max_words = 30

[column.rules]
dash = '\\s-\\s'

[[column]]
name = "note"
type = "check"
text = "{{file:line.txt}}"

[pricing]
# a table after the columns
"""


class SpecEdit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.spec = self.dir / "names.toml"
        self.spec.write_text(SPEC, encoding="utf-8")
        (self.dir / "line.txt").write_text("{{clean}} is hard to reach", encoding="utf-8")
        self.list = self.dir / "list.csv"
        self.list.write_text("email,company\na@x.com,\"Acme, Inc.\"\nb@y.com,Beta LLC\n", encoding="utf-8")

    def apply(self, op, **kw):
        return spec_edit.apply(self.spec, self.list, "names", op, **kw)

    def load(self):
        with self.spec.open("rb") as handle:
            return tomllib.load(handle)

    def test_reading_keeps_includes_as_written(self):
        cols = spec_edit.columns(self.spec)
        self.assertEqual([c["name"] for c in cols], ["clean", "line", "note"])
        self.assertEqual(cols[2]["text"], "{{file:line.txt}}")
        self.assertEqual(cols[1]["rules"], {"dash": "\\s-\\s"})
        files = spec_edit.file_fields(self.spec, cols[2])
        self.assertEqual(files["text"], {"path": "line.txt", "text": "{{clean}} is hard to reach"})

    def test_an_update_rewrites_only_that_column(self):
        cols = spec_edit.columns(self.spec)
        line = {**cols[1], "max_words": 25}
        self.apply("update", name="line", column=line)
        text = self.spec.read_text(encoding="utf-8")
        self.assertIn("# A comment at the top that must survive.", text)
        self.assertIn("max_usd = 0.10   # a comment on the budget", text)
        self.assertIn("# a table after the columns", text)
        data = self.load()
        self.assertEqual(data["column"][1]["max_words"], 25)
        self.assertEqual(data["column"][1]["rules"], {"dash": "\\s-\\s"})  # the pattern survives as written
        self.assertEqual(data["column"][0], {"name": "clean", "type": "normalize", "text": "{{company}}"})
        self.assertIn("pricing", data)
        history = list((self.dir / "runs" / "names" / "_spec-history").iterdir())
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].read_text(encoding="utf-8"), SPEC)

    def test_insert_and_delete(self):
        self.apply("insert", index=1, column={"name": "again", "type": "normalize", "text": "{{clean}}"})
        self.assertEqual([c["name"] for c in self.load()["column"]], ["clean", "again", "line", "note"])
        self.apply("delete", name="again")
        self.assertEqual([c["name"] for c in self.load()["column"]], ["clean", "line", "note"])

    def test_a_change_that_fails_the_check_is_undone(self):
        before = self.spec.read_text(encoding="utf-8")
        with self.assertRaises(spec_edit.EditError) as caught:
            self.apply("insert", column={"name": "bad", "type": "normalize", "text": "{{no_such_column}}"})
        self.assertTrue(any("no_such_column" in p for p in caught.exception.problems))
        self.assertEqual(self.spec.read_text(encoding="utf-8"), before)
        with self.assertRaises(spec_edit.EditError):
            self.apply("delete", name="clean")  # "line" reads {{clean}}
        self.assertEqual(self.spec.read_text(encoding="utf-8"), before)

    def test_a_file_include_is_edited_in_its_file_and_undone_with_the_spec(self):
        cols = spec_edit.columns(self.spec)
        self.apply("update", name="note", column=cols[2], files={"line.txt": "buyers are spread out"})
        self.assertEqual((self.dir / "line.txt").read_text(encoding="utf-8"), "buyers are spread out")
        # The spec change fails the check, so the file goes back too.
        with self.assertRaises(spec_edit.EditError):
            self.apply("update", name="note", column={**cols[2], "min_words": -1}, files={"line.txt": "changed"})
        self.assertEqual((self.dir / "line.txt").read_text(encoding="utf-8"), "buyers are spread out")
        with self.assertRaises(spec_edit.EditError):
            self.apply("update", name="note", column=cols[2], files={"../outside.txt": "x"})

    def test_a_rename_carries_every_reference_with_it(self):
        self.apply("rename", name="clean", column={"name": "company_clean"})
        cols = self.load()["column"]
        self.assertEqual([c["name"] for c in cols], ["company_clean", "line", "note"])
        self.assertEqual(cols[1]["text"], "{{company_clean}}")
        self.assertEqual(cols[2]["text"], "{{file:line.txt}}")  # the include stays; its file changes
        self.assertEqual((self.dir / "line.txt").read_text(encoding="utf-8"), "{{company_clean}} is hard to reach")
        self.assertIn("# A comment at the top that must survive.", self.spec.read_text(encoding="utf-8"))
        with self.assertRaises(spec_edit.EditError):
            self.apply("rename", name="company_clean", column={"name": "line"})  # taken

    def test_refusals(self):
        cols = spec_edit.columns(self.spec)
        for op, kw in [("update", {"name": "nope", "column": cols[0]}),
                       ("update", {"name": "clean", "column": {**cols[0], "name": "renamed"}}),
                       ("insert", {"column": {"name": "Bad Name", "type": "normalize", "text": "x"}}),
                       ("insert", {"column": {"name": "clean", "type": "normalize", "text": "x"}}),
                       ("insert", {"column": {"name": "untyped", "text": "x"}}),
                       ("rename", {"name": "clean"})]:
            with self.subTest(op=op, kw=kw), self.assertRaises(spec_edit.EditError):
                self.apply(op, **kw)

    def test_dump_round_trips_awkward_values(self):
        column = {"name": "x", "type": "check", "text": "it's {{a}}", "multi": "line one\nline two's",
                  "pattern": "\\bword\\b", "nums": [1, 2.5], "flag": True, "table": {"only if": "yes"}}
        self.assertEqual(tomllib.loads(spec_edit.dump(column))["column"][0], column)


if __name__ == "__main__":
    unittest.main()


class Budget(SpecEdit):
    def test_the_cap_changes_only_its_own_line(self):
        spec_edit.set_budget(self.spec, "names", 2.5)
        text = self.spec.read_text(encoding="utf-8")
        self.assertIn("max_usd = 2.50   # a comment on the budget", text)
        self.assertEqual(text.replace("2.50", "0.10"), SPEC)
        self.assertEqual(len(list((self.dir / "runs" / "names" / "_spec-history").iterdir())), 1)

    def test_a_spec_without_a_budget_gets_one_before_its_columns(self):
        self.spec.write_text(SPEC.replace("[budget]\nmax_usd = 0.10   # a comment on the budget\n", ""), encoding="utf-8")
        spec_edit.set_budget(self.spec, "names", 3)
        self.assertEqual(self.load()["budget"]["max_usd"], 3.0)
        self.assertEqual(len(self.load()["column"]), 3)

    def test_a_bad_cap_is_refused(self):
        with self.assertRaises(spec_edit.EditError):
            spec_edit.set_budget(self.spec, "names", -1)
        self.assertEqual(self.spec.read_text(encoding="utf-8"), SPEC)


for _name in [n for n in dir(SpecEdit) if n.startswith("test_")]:
    setattr(Budget, _name, None)
