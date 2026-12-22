"""An agent whose sandbox shuts ListMason out of its own folder is told so, and what to do."""

import contextlib
import io
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from listmason import cli, env

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


class ShutOut(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        patch = mock.patch.dict(os.environ, LISTMASON_HOME=tmp.name)
        patch.start()
        self.addCleanup(patch.stop)

    def check(self, error):
        out = io.StringIO()
        with mock.patch.object(env, "load", side_effect=error), contextlib.redirect_stdout(out):
            code = cli.main(["check", str(EXAMPLES / "company-research.toml"), "--csv", str(EXAMPLES / "companies.csv")])
        return code, out.getvalue()

    def test_a_closed_folder_is_named_with_what_to_do(self):
        for error in (PermissionError(1, "Operation not permitted", str(self.home / ".env")), sqlite3.OperationalError("unable to open database file")):
            with mock.patch.object(tempfile, "TemporaryFile", side_effect=PermissionError(1, "Operation not permitted")):
                code, said = self.check(error)
            self.assertEqual(code, 1)
            self.assertIn(str(self.home), said)
            self.assertIn("sandbox", said)
            self.assertNotIn("internal error", said)

    def test_any_other_problem_is_still_reported_as_it_is(self):
        code, said = self.check(PermissionError(13, "Permission denied", "/somewhere/else.csv"))
        self.assertEqual(code, 1)
        self.assertIn("/somewhere/else.csv", said)
        self.assertNotIn("sandbox", said)
        self.assertEqual(env.blocked(ValueError("x")), "")


if __name__ == "__main__":
    unittest.main()
