"""Opening ListMason without a terminal: what the Windows shortcut holds, and what it says when it cannot open."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from listmason import cli, launch

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "install-app-windows.py"


class WithoutATerminal(unittest.TestCase):
    def test_the_server_never_runs_on_the_python_that_has_no_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("python.exe", "pythonw.exe"):
                (Path(tmp) / name).touch()
            with mock.patch.object(launch.sys, "executable", str(Path(tmp) / "pythonw.exe")):
                self.assertEqual(Path(launch._python()).name, "python.exe")
        self.assertEqual(launch._python(), sys.executable)

    @unittest.skipUnless(os.name == "nt", "the shortcut is for Windows")
    def test_a_problem_is_shown_in_a_window(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(launch, "tell") as tell, \
                mock.patch.object(cli.sys, "stderr", None), mock.patch.object(cli.sys, "stdout", None):
            self.assertEqual(cli.main(["app", str(Path(tmp) / "moved")]), 2)
            self.assertIn("moved", tell.call_args.args[0])
            with mock.patch.object(launch, "ensure", side_effect=OSError("port 8765 is in use")):
                cli.main(["app", tmp])
            self.assertIn("port 8765 is in use", tell.call_args.args[0])


class WhenItCannotOpen(unittest.TestCase):
    def test_the_reason_is_printed(self):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(launch, "ensure", side_effect=OSError("port 8765 is in use")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["app", tmp]), 1)
        self.assertIn("port 8765 is in use", out.getvalue() + err.getvalue())


class TheShortcut(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "checked for real below")
    def test_other_systems_are_sent_to_their_own_script(self):
        done = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn("install-app.sh", done.stderr)

    @unittest.skipUnless(os.name == "nt", "the shortcut is for Windows")
    def test_it_opens_this_copy_on_the_tables_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            tables = Path(tmp) / "my tables"
            done = subprocess.run([sys.executable, str(SCRIPT), str(tables), "--to", tmp], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            read = "$l = (New-Object -ComObject WScript.Shell).CreateShortcut($env:LM_LINK); " \
                   "@{target=$l.TargetPath; arguments=$l.Arguments; folder=$l.WorkingDirectory; icon=$l.IconLocation} | ConvertTo-Json"
            link = json.loads(subprocess.run(["powershell", "-NoProfile", "-Command", read], capture_output=True, text=True, check=True,
                                             env={**os.environ, "LM_LINK": str(Path(tmp) / "ListMason.lnk")}).stdout)
            self.assertEqual(Path(link["target"]).name.lower(), "pythonw.exe")
            self.assertEqual(link["arguments"], f'-m listmason app "{tables.resolve()}"')
            self.assertTrue(Path(link["folder"]).samefile(SCRIPT.parent.parent))
            self.assertTrue(Path(link["icon"].rsplit(",", 1)[0]).is_file())


if __name__ == "__main__":
    unittest.main()
