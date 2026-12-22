"""Runs an agent starts from the command line: the app sees them as they happen,
and a person can stop one."""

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

from listmason import app_server, cli, runner, spec_edit
from listmason.columns.base import Result

from tests.test_core import fake_type

SPEC = '''name = "job"
list = "list.csv"

[budget]
max_usd = 1.0

[[column]]
name = "line"
type = "fake"
text = "{{company}}"
workers = 1

[[column]]
name = "echo"
type = "fake"
text = "{{line}} again"
workers = 1
'''


class LiveRuns(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / "job.toml").write_text(SPEC, encoding="utf-8")
        (self.dir / "list.csv").write_text("company\n" + "\n".join(f"co{i}" for i in range(6)) + "\n", encoding="utf-8")
        self.runs = self.dir / "runs" / "job"

    def sample(self, behaviour, *extra):
        """`listmason sample` on the table, with a column type that does what the test says."""
        out = io.StringIO()
        with mock.patch.object(cli, "load_registry", lambda: {"fake": fake_type(behaviour=behaviour)}), \
                mock.patch.dict("os.environ", {"LISTMASON_HOME": str(self.dir / "home")}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["sample", str(self.dir / "job.toml"), "--json", *extra])
        return code, json.loads(out.getvalue())

    def test_the_app_sees_a_run_it_did_not_start(self):
        seen = []

        def behaviour(cfg):
            job = app_server.table_job(self.dir, "job")
            state = app_server.live_state(app_server._live_file(self.dir, "job"))
            seen.append((job, state, app_server.watch(self.dir)))
            return Result.ok(cfg["text"].upper(), source="fake")

        code, summary = self.sample(behaviour)
        self.assertEqual(code, 0)
        job, state, watched = seen[3]
        self.assertEqual((job["state"], job["by"], job["mode"]), ("running", "agent", "sample"))
        self.assertEqual(state["cells_done"], 3)
        self.assertEqual((state["total_cells"], state["column"], state["max_usd"]), (12, "line", 1.0))
        self.assertEqual(state["rows"][0]["cells"]["line"]["value"], "CO0")
        self.assertEqual(watched["running"], ["job"])

        after = app_server.table_job(self.dir, "job")
        self.assertEqual((after["state"], after["run"]), ("done", Path(summary["out_dir"]).name))
        now = app_server.watch(self.dir)
        self.assertEqual(now["running"], [])
        self.assertNotEqual(now["stamp"], watched["stamp"])  # a new run is there to read

    def test_nothing_else_starts_or_changes_while_an_agent_runs(self):
        refused = []

        def behaviour(cfg):
            for act in (lambda: app_server.change_column(self.dir, "job", {"op": "delete", "name": "echo"}),
                        lambda: app_server.set_dedupe(self.dir, "job", ["company"]),
                        lambda: app_server.start_full(self.dir, "job", {})):
                try:
                    act()
                except app_server.ReviewError as exc:
                    refused.append(str(exc))
            refused.append(app_server.start_sample(self.dir, "job")["by"])  # shown the run that is going instead
            return Result.ok("x", source="fake")

        self.sample(behaviour, "--rows", "1")
        self.assertEqual(len(refused), 8)
        self.assertTrue(all("a run of this table is going" in r for r in refused[:3]))
        self.assertEqual(refused[3], "agent")

    def test_stop_keeps_what_is_done_and_tells_the_agent(self):
        def behaviour(cfg):
            if cfg["text"] == "co2":
                self.assertTrue(app_server.stop_job(self.dir, "job")["stopping"])
            return Result.ok(cfg["text"].upper(), source="fake")

        code, summary = self.sample(behaviour)
        self.assertEqual((code, summary["status"]), (5, "stopped"))
        line, echo = summary["columns"]
        self.assertEqual((line["ok"], line["not_run"]), (3, 3))
        self.assertEqual((echo["ok"], echo["not_run"]), (0, 6))
        # A stopped sample is not one a full run can be started on.
        self.assertIsNone(runner.find_sample(self.runs, summary["spec_hash"], summary["list_sha256"]))
        # And the request does not stop the next run.
        code, summary = self.sample(lambda cfg: Result.ok("y", source="fake"))
        self.assertEqual((code, summary["status"]), (0, "complete"))

    def test_a_run_that_was_killed_is_not_shown_as_running(self):
        self.runs.mkdir(parents=True)
        (self.runs / runner.LIVE_FILE).write_text(json.dumps(
            {"event": "start", "mode": "run", "by": "agent", "started": 1.0, "columns": [], "rows": []}) + "\n", encoding="utf-8")
        job = app_server.table_job(self.dir, "job")
        self.assertEqual(job["state"], "failed")
        self.assertIn("does not pay for them twice", job["problems"][0])
        with self.assertRaises(app_server.ReviewError):
            app_server.stop_job(self.dir, "job")

    def test_two_runs_at_once_do_not_write_over_each_other(self):
        self.runs.mkdir(parents=True)
        first = runner._Live(self.runs / runner.LIVE_FILE)
        first.write({"event": "start"})
        second = runner._Live(self.runs / runner.LIVE_FILE)
        second.write({"event": "start", "second": True})
        self.assertEqual((self.runs / runner.LIVE_FILE).read_text(encoding="utf-8"), '{"event": "start"}\n')
        self.assertTrue(runner.live_held(self.runs / runner.LIVE_FILE))
        first.close()
        self.assertFalse(runner.live_held(self.runs / runner.LIVE_FILE))

    def test_an_agent_can_read_any_name_whatever_the_system_encoding(self):
        """On Windows, output that goes to another program starts out in an encoding with no Ł."""
        (self.dir / "list.csv").write_text("company\nŁódź Software\n", encoding="utf-8")
        (self.dir / "job.toml").write_text(SPEC.split("[[column]]")[0] + '[[column]]\nname = "clean"\ntype = "normalize"\ntext = "{{company}}"\n', encoding="utf-8")
        environment = {**os.environ, "PYTHONIOENCODING": "cp1252", "LISTMASON_HOME": str(self.dir / "home")}

        def command(*args):
            done = subprocess.run([sys.executable, "-m", "listmason", *args], cwd=spec_edit.REPO, env=environment, capture_output=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            return done.stdout.decode("utf-8")

        made = json.loads(command("sample", str(self.dir / "job.toml"), "--json"))
        self.assertIn("Łódź", command("show", made["out_dir"]))


if __name__ == "__main__":
    unittest.main()
