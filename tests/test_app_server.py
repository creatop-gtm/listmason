"""The table app's server: it reads a folder's runs and writes review decisions through review.apply."""

import contextlib
import csv
import io
import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from listmason import app_server, cli, review
from tests.test_review import ReviewFlow


class AppServer(ReviewFlow):
    def real(self, *argv):
        """The command line with the real column types, not the test's fake one."""
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"LISTMASON_HOME": str(self.dir / "home")}), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([*argv, "--json"])
        return code, json.loads(out.getvalue())

    def sample(self):
        code, summary = self.job("sample")
        self.assertEqual(code, 0)
        return Path(summary["out_dir"])

    def test_the_folder_lists_tables_with_runs(self):
        run_dir = self.sample()
        ws = app_server.workspace(self.dir)
        self.assertEqual([t["name"] for t in ws["tables"]], ["job"])
        self.assertEqual(ws["tables"][0]["runs"][0]["id"], run_dir.name)
        self.assertEqual(ws["tables"][0]["runs"][0]["list"], "list.csv")

    def test_a_run_comes_with_rows_cells_and_the_column_to_sign_off(self):
        run_dir = self.sample()
        data = app_server.run_payload(self.dir, "job", run_dir.name)
        self.assertEqual([s["name"] for s in data["steps"]], ["line", "echo"])
        self.assertEqual(data["edit_column"], "echo")
        self.assertEqual(data["shown_inputs"][0], "company")
        self.assertEqual(len(data["rows"]), 4)
        first = data["rows"][0]
        self.assertEqual(first["cells"]["echo"]["value"], "CO0 SELLS THING0")
        self.assertEqual((first["decision"], first["note"], first["edited"]), ("", "", None))

    def test_a_sample_writes_every_cell_live_and_the_server_reads_it(self):
        live = self.dir / "runs" / "job" / "_live.jsonl"
        code, summary = self.listmason("sample", str(self.dir / "job.toml"), "--csv", str(self.dir / "list.csv"),
                                    "--live", str(live))
        self.assertEqual(code, 0)
        events = [json.loads(line) for line in live.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(events[0]["event"], "start")
        self.assertEqual([c["name"] for c in events[0]["columns"]], ["line", "echo"])
        self.assertEqual(len(events[0]["rows"]), 4)
        cells = [e for e in events if e["event"] == "cell"]
        self.assertEqual(len(cells), 8)  # 4 rows, 2 columns
        self.assertEqual(sorted(e["column"] for e in events if e["event"] == "column"), ["echo", "line"])
        self.assertEqual(events[-1], {"event": "end", "run": Path(summary["out_dir"]).name, "status": "complete"})
        state = app_server.live_state(live)
        self.assertTrue(state["done"])
        self.assertEqual(state["rows"][0]["cells"]["echo"]["value"], "CO0 SELLS THING0")
        # A full run sends its first rows, and counts every cell.
        first = app_server.live_state(live, row_limit=2)
        self.assertEqual((len(first["rows"]), first["total_rows"], first["cells_done"]), (2, 4, 8))
        self.assertEqual(first["column_done"], {"line": 4, "echo": 4})  # every row, not only those sent

    def test_a_new_list_keeps_its_letters_and_its_columns(self):
        for name, text, kept in (("commas", "company,note\r\nŁódź,\"a; b\"\r\n", "company,note\r\nŁódź,\"a; b\"\r\n"),
                                 ("semicolons", "company;note\r\nŁódź;\"a, b\"\r\n", "company,note\nŁódź,\"a, b\"\n"),
                                 ("tabs", "company\tnote\nŁódź\tx\n", "company,note\nŁódź,x\n")):
            made = app_server.create_table(self.dir, name, f"{name}.csv", text)
            self.assertEqual((made["headers"], made["rows"]), (["company", "note"], 1), name)
            self.assertEqual((self.dir / name / f"{name}.csv").read_bytes().decode("utf-8"), kept)
        with self.assertRaises(review.ReviewError):
            app_server.create_table(self.dir, "picture", "p.csv", "\0PNG\nx\n")
        (self.dir / "old.csv").write_bytes("company\nCafé\n".encode("cp1252"))
        code, out = self.real("table", "new", "Old", "--csv", str(self.dir / "old.csv"), "--root", str(self.dir))
        self.assertEqual(code, 1)
        self.assertIn("not UTF-8", out["problems"][0])

    def test_one_decision_for_several_rows_is_one_write(self):
        name = self.sample().name
        app_server.save_review(self.dir, "job", name, {"row": 3, "decision": "reject", "note": "too big"})
        with mock.patch.object(app_server.review, "apply", wraps=review.apply) as written:
            counts = app_server.save_review(self.dir, "job", name, {"rows": [2, 3, 4], "decision": "approve"})
        self.assertEqual(written.call_count, 1)
        self.assertEqual((counts["approved"], counts["rejected"], counts["undecided"]), (3, 0, 1))
        rows = {r["row"]: r for r in app_server.run_payload(self.dir, "job", name)["rows"]}
        self.assertEqual((rows[3]["decision"], rows[3]["note"]), ("approve", "too big"))  # the note stays
        app_server.save_review(self.dir, "job", name, {"rows": [3, 4], "decision": ""})
        rows = {r["row"]: r for r in app_server.run_payload(self.dir, "job", name)["rows"]}
        self.assertEqual([(rows[n]["decision"], rows[n]["note"]) for n in (2, 3, 4)], [("approve", ""), ("", "too big"), ("", "")])
        for wrong in ({"rows": [2, 99], "decision": "reject"}, {"rows": [], "decision": "reject"},
                      {"rows": [2], "decision": "reject", "text": "x"}, {"rows": [2]}, {"rows": [2], "decision": "maybe"}):
            with self.assertRaises(review.ReviewError):
                app_server.save_review(self.dir, "job", name, wrong)
        self.assertEqual(app_server.run_payload(self.dir, "job", name)["rows"][0]["decision"], "approve")  # none half done

    def test_a_save_waits_for_the_one_before_it(self):
        """A and R pressed quickly send their saves together. Each save empties the review file and
        writes it again, and a second one that read it in between was refused as broken."""
        name = self.sample().name
        app_server.save_review(self.dir, "job", name, {"row": 2, "decision": "approve"})
        write, emptied, refused = Path.write_text, threading.Event(), []

        def slowly(path, text, **options):
            if path.name == app_server.APP_REVIEW and not emptied.is_set():
                write(path, "", **options)
                emptied.set()
                time.sleep(0.3)
            return write(path, text, **options)

        def save(row, decision):
            try:
                app_server.save_review(self.dir, "job", name, {"row": row, "decision": decision})
            except Exception as exc:
                refused.append(exc)

        first = threading.Thread(target=save, args=(3, "reject"))
        with mock.patch.object(Path, "write_text", slowly):
            first.start()
            self.assertTrue(emptied.wait(5))
            save(4, "approve")
            first.join()
        self.assertEqual(refused, [])
        rows = {r["row"]: r["decision"] for r in app_server.run_payload(self.dir, "job", name)["rows"]}
        self.assertEqual([rows[n] for n in (2, 3, 4)], ["approve", "reject", "approve"])

    def test_unknown_tables_and_runs_are_refused(self):
        run_dir = self.sample()
        with self.assertRaises(app_server.NotFound):
            app_server.run_payload(self.dir, "job", "../../etc")
        with self.assertRaises(app_server.NotFound):
            app_server.run_payload(self.dir, "nope", run_dir.name)

    def test_decisions_notes_and_edits_are_saved_and_stick(self):
        run_dir = self.sample()
        name = run_dir.name
        app_server.save_review(self.dir, "job", name, {"row": 2, "decision": "approve", "note": "good"})
        app_server.save_review(self.dir, "job", name, {"row": 3, "decision": "reject"})
        counts = app_server.save_review(self.dir, "job", name, {"row": 4, "text": "My own line"})
        self.assertEqual((counts["approved"], counts["rejected"], counts["undecided"]), (1, 1, 2))

        data = app_server.run_payload(self.dir, "job", name)
        by_row = {r["row"]: r for r in data["rows"]}
        self.assertEqual((by_row[2]["decision"], by_row[2]["note"]), ("approve", "good"))
        self.assertEqual(by_row[3]["decision"], "reject")
        self.assertEqual(by_row[4]["edited"], "My own line")

        record = json.loads((run_dir / review.RECORD).read_text(encoding="utf-8"))
        self.assertEqual(record["decisions"], {"2": "approve", "3": "reject", "4": "", "5": ""})
        overrides = json.loads((run_dir.parent / review.OVERRIDES).read_text(encoding="utf-8"))
        kinds = sorted(entry["echo"]["kind"] for entry in overrides.values())
        self.assertEqual(kinds, ["edit", "reject"])

        # Undoing a decision is a change like any other.
        app_server.save_review(self.dir, "job", name, {"row": 3, "decision": ""})
        data = app_server.run_payload(self.dir, "job", name)
        self.assertEqual({r["row"]: r for r in data["rows"]}[3]["decision"], "")

    def test_a_bad_change_is_refused(self):
        run_dir = self.sample()
        with self.assertRaises(review.ReviewError):
            app_server.save_review(self.dir, "job", run_dir.name, {"row": 99, "decision": "approve"})
        with self.assertRaises(review.ReviewError):
            app_server.save_review(self.dir, "job", run_dir.name, {"row": 2, "decision": "maybe"})

    def test_over_http_writes_need_the_page_header(self):
        run_dir = self.sample()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), app_server._handler(self.dir))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        with urllib.request.urlopen(base + "/api/workspace") as response:
            self.assertEqual(json.load(response)["tables"][0]["name"], "job")
        url = f"{base}/api/review?table=job&run={run_dir.name}"
        body = json.dumps({"row": 2, "decision": "approve"}).encode()
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(urllib.request.Request(url, data=body, method="POST"))
        self.assertEqual(caught.exception.code, 403)
        request = urllib.request.Request(url, data=body, method="POST", headers={"X-ListMason": "1"})
        with urllib.request.urlopen(request) as response:
            self.assertEqual(json.load(response)["approved"], 1)


    # -- a new table, made in the app -------------------------------------------

    def test_a_new_table_is_a_folder_with_its_list_and_a_spec_with_no_columns(self):
        made = app_server.create_table(self.dir, "Headcount Growth!", "Leads Nov.csv",
                                       "company,website\nAcme,acme.com\nBeta,beta.io\n")
        self.assertEqual(made["table"], "headcount-growth")
        self.assertEqual((made["list"], made["rows"]), ("leads-nov.csv", 2))
        spec = self.dir / "headcount-growth" / "headcount-growth.toml"
        self.assertIn('list = "leads-nov.csv"', spec.read_text(encoding="utf-8"))
        self.assertIn("review = true", spec.read_text(encoding="utf-8"))

        # It is a table before it has run: the list shows, with no steps.
        ws = app_server.workspace(self.dir)
        self.assertEqual(ws["tables"][0]["name"], "headcount-growth")
        self.assertEqual(ws["tables"][0]["runs"], [])
        data = app_server.run_payload(self.dir, "headcount-growth", "")
        self.assertEqual((data["steps"], data["shown_inputs"][0], len(data["rows"])), ([], "company", 2))
        self.assertEqual(data["rows"][0]["row"], 2)  # the list's own line number, as in a run
        info = app_server.spec_payload(self.dir, "headcount-growth")
        self.assertEqual((info["columns"], info["spec_hash"], info["list_rows"]), ([], None, 2))
        self.assertEqual(info["headers"], ["company", "website"])

        # Nothing to sample or run yet.
        with self.assertRaises(review.ReviewError):
            app_server.start_sample(self.dir, "headcount-growth")
        self.assertFalse(app_server.full_plan(self.dir, "headcount-growth")["ready"])

    def test_the_first_column_goes_into_a_new_table(self):
        app_server.create_table(self.dir, "fresh", "l.csv", "company\nAcme Inc.\n")
        app_server.change_column(self.dir, "fresh", {"op": "insert", "column": {
            "name": "company_clean", "type": "normalize", "text": "{{company}}"}})
        info = app_server.spec_payload(self.dir, "fresh")
        self.assertEqual([c["name"] for c in info["columns"]], ["company_clean"])
        self.assertTrue(info["spec_hash"])

    def test_a_new_table_is_refused_when_the_name_or_the_list_is_wrong(self):
        self.sample()
        with self.assertRaises(review.ReviewError):
            app_server.create_table(self.dir, "job", "x.csv", "a\n1\n")  # the name is taken
        with self.assertRaises(review.ReviewError):
            app_server.create_table(self.dir, "empty", "x.csv", "a,b\n")  # no rows
        self.assertFalse((self.dir / "empty").exists())  # nothing left behind
        with self.assertRaises(review.ReviewError):
            app_server.create_table(self.dir, "twice", "x.csv", "a,a\n1,2\n")

    # -- folders ----------------------------------------------------------------

    def test_folders_hold_tables_and_show_empty_until_used(self):
        self.assertEqual(app_server.create_folder(self.dir, "Vertical Software")["folder"], "vertical-software")
        (self.dir / "_put-away").mkdir()
        folders = {f["name"]: f for f in app_server.workspace(self.dir)["folders"]}
        self.assertEqual(folders["vertical-software"]["tables"], 0)
        self.assertNotIn("_put-away", folders)
        with self.assertRaises(review.ReviewError):
            app_server.create_folder(self.dir, "vertical software")  # the same slug

        made = app_server.create_table(self.dir, "Credit unions", "cu.csv", "company\nAcme\n", "vertical-software")
        self.assertEqual(made["spec"], "vertical-software/credit-unions/credit-unions.toml")
        ws = app_server.workspace(self.dir)
        self.assertEqual({t["name"]: t["folder"] for t in ws["tables"]}["credit-unions"], "vertical-software")
        self.assertEqual({f["name"]: f["tables"] for f in ws["folders"]}["vertical-software"], 1)
        with self.assertRaises(review.ReviewError):
            app_server.create_table(self.dir, "elsewhere", "x.csv", "a\n1\n", "no-such-folder")
        with self.assertRaises(review.ReviewError):
            app_server.create_table(self.dir, "escape", "x.csv", "a\n1\n", "../outside")

    def test_a_table_moves_with_its_runs_and_its_go_still_counts(self):
        app_server.create_table(self.dir, "loose", "l.csv", "company\nAcme Inc.\nBeta LLC\n")
        app_server.change_column(self.dir, "loose", {"op": "insert", "column": {
            "name": "company_clean", "type": "normalize", "text": "{{company}}"}})
        code, _ = self.real("sample", str(self.dir / "loose" / "loose.toml"), "--csv", str(self.dir / "loose" / "l.csv"))
        self.assertEqual(code, 0)
        sample_run = app_server.workspace(self.dir)["tables"][0]["runs"][0]["id"]
        app_server.record_go(self.dir, "loose", sample_run)

        app_server.create_folder(self.dir, "kept")
        moved = app_server.move_table(self.dir, "loose", "kept")
        self.assertEqual(moved["spec"], "kept/loose/loose.toml")
        self.assertFalse((self.dir / "loose").exists())
        table = {t["name"]: t for t in app_server.workspace(self.dir)["tables"]}["loose"]
        self.assertEqual((table["folder"], table["runs"][0]["id"]), ("kept", sample_run))
        self.assertEqual(len(app_server.run_payload(self.dir, "loose", sample_run)["rows"]), 2)
        # The go recorded before the move still clears the full run after it.
        plan = app_server.full_plan(self.dir, "loose")
        self.assertEqual((plan["ready"], plan["verdict"]), (True, "go"))
        code, summary = self.real("run", str(self.dir / "kept" / "loose" / "loose.toml"),
                                    "--csv", str(self.dir / "kept" / "loose" / "l.csv"))
        self.assertEqual((code, summary["status"]), (0, "complete"))

        with self.assertRaises(review.ReviewError):
            app_server.move_table(self.dir, "loose", "kept")  # already there
        with self.assertRaises(review.ReviewError):
            app_server.move_table(self.dir, "loose", "nowhere")

    def test_a_table_that_shares_its_folder_does_not_move(self):
        self.sample()  # job.toml sits directly in the opened folder
        app_server.create_folder(self.dir, "kept")
        with self.assertRaises(review.ReviewError):
            app_server.move_table(self.dir, "job", "kept")
        shared = self.dir / "shared"
        shared.mkdir()
        for name in ("a", "b"):
            (shared / f"{name}.toml").write_text(f'name = "{name}"\nlist = "l.csv"\n', encoding="utf-8")
        (shared / "l.csv").write_text("company\nAcme\n", encoding="utf-8")
        with self.assertRaises(review.ReviewError):
            app_server.move_table(self.dir, "a", "kept")
        self.assertTrue((shared / "a.toml").exists())

    def test_a_tables_folder_opens_in_the_computers_file_manager(self):
        app_server.create_folder(self.dir, "kept")
        app_server.create_table(self.dir, "loose", "l.csv", "company\nAcme\n", "kept")
        home = str(self.dir / "kept" / "loose")
        for system, command in (("darwin", ["open", "-a", "Finder", home]), ("linux", ["xdg-open", home])):
            with mock.patch.object(app_server.sys, "platform", system), \
                    mock.patch.object(app_server.subprocess, "run") as ran:
                self.assertEqual(app_server.reveal_table(self.dir, "loose"), {"folder": home})
            self.assertEqual(ran.call_args.args[0], command)
        with mock.patch.object(app_server.sys, "platform", "win32"), \
                mock.patch.object(app_server.os, "startfile", create=True) as started:
            app_server.reveal_table(self.dir, "loose")
        started.assert_called_once_with(home)
        with mock.patch.object(app_server.sys, "platform", "linux"), \
                mock.patch.object(app_server.subprocess, "run", side_effect=FileNotFoundError), \
                self.assertRaises(review.ReviewError) as failed:
            app_server.reveal_table(self.dir, "loose")
        self.assertIn(home, str(failed.exception))  # still says where the folder is
        with self.assertRaises(app_server.NotFound):
            app_server.reveal_table(self.dir, "../outside")

    # -- the full run -----------------------------------------------------------

    def test_the_full_run_needs_a_sample_of_the_spec_as_it_stands(self):
        run_dir = self.sample()
        plan = app_server.full_plan(self.dir, "job")
        self.assertTrue(plan["ready"])
        self.assertEqual((plan["sample"]["run"], plan["rows"], plan["review_required"]), (run_dir.name, 4, True))
        self.assertIsNone(plan["verdict"])
        # A changed column means the sample no longer vouches for the spec.
        spec = self.dir / "job.toml"
        spec.write_text(spec.read_text(encoding="utf-8").replace("{{line}}", "{{line}}!"), encoding="utf-8")
        plan = app_server.full_plan(self.dir, "job")
        self.assertFalse(plan["ready"])
        self.assertIn("Run a sample first", plan["reason"])

    def test_the_plan_says_which_columns_the_money_goes_to(self):
        path = self.sample() / "summary.json"
        summary = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(sum(c["projected_full_cost_usd"] for c in summary["columns"]), summary["projected_full_cost_usd"])
        self.assertEqual(app_server.full_plan(self.dir, "job")["split"], [
            {"name": c["name"], "usd": c["projected_full_cost_usd"]}
            for c in sorted(summary["columns"], key=lambda c: -c["projected_full_cost_usd"]) if c["projected_full_cost_usd"]])
        summary["columns"][0]["projected_full_cost_usd"], summary["columns"][1]["projected_full_cost_usd"] = 0.5, 2.0
        path.write_text(json.dumps(summary), encoding="utf-8")
        self.assertEqual(app_server.full_plan(self.dir, "job")["split"],
                         [{"name": "echo", "usd": 2.0}, {"name": "line", "usd": 0.5}])
        # A sample made by an older version has no split, and still clears the full run.
        for c in summary["columns"]:
            del c["projected_full_cost_usd"]
        path.write_text(json.dumps(summary), encoding="utf-8")
        plan = app_server.full_plan(self.dir, "job")
        self.assertEqual((plan["split"], plan["ready"]), ([], True))

    def test_the_go_is_recorded_only_when_given_and_then_the_run_starts(self):
        run_dir = self.sample()
        started = []
        with mock.patch.object(app_server, "_start_job", lambda f, t, mode: started.append(mode) or {"state": "running"}):
            with self.assertRaises(review.ReviewError):
                app_server.start_full(self.dir, "job", {})  # no go
            self.assertEqual(started, [])
            self.assertIsNone(review.verdict_for(run_dir))
            app_server.save_review(self.dir, "job", run_dir.name, {"row": 2, "decision": "approve", "note": "fine"})
            app_server.start_full(self.dir, "job", {"go": True})
        self.assertEqual(started, ["run"])
        self.assertEqual(review.verdict_for(run_dir), "go")
        # The go keeps the review it was given on, and a later decision keeps the go.
        data = app_server.run_payload(self.dir, "job", run_dir.name)
        self.assertEqual({r["row"]: r for r in data["rows"]}[2]["note"], "fine")
        app_server.save_review(self.dir, "job", run_dir.name, {"row": 3, "decision": "reject"})
        self.assertEqual(review.verdict_for(run_dir), "go")
        # And `listmason run` itself now accepts it.
        code, summary = self.job("run")
        self.assertEqual(code, 0, summary)

    def test_picked_rows_start_a_run_of_just_those_rows(self):
        self.sample()
        column = app_server.spec_edit.columns(self.dir / "job.toml")[0]["name"]
        started = []
        with mock.patch.object(app_server, "_start_job",
                               lambda f, t, mode, extra=None: started.append((mode, extra)) or {"state": "running"}):
            app_server.start_sample(self.dir, "job")
            app_server.start_sample(self.dir, "job", {"rows": [7, 3, 3], "refresh": [column]})
            with self.assertRaises(review.ReviewError):
                app_server.start_sample(self.dir, "job", {"rows": [3], "refresh": ["no_such_column"]})
            with self.assertRaises(review.ReviewError):
                app_server.start_sample(self.dir, "job", {"rows": ["x"]})
            with self.assertRaises(review.ReviewError):
                app_server.start_sample(self.dir, "job", {"rows": list(range(2, app_server.MAX_PICKED_ROWS + 4))})
        self.assertEqual(started, [("sample", []), ("sample", ["--only-rows", "3,7", "--refresh", column])])

    def test_a_projection_over_the_cap_needs_a_higher_cap(self):
        self.sample()
        with mock.patch.object(app_server, "full_plan", lambda f, t: {
                "ready": True, "reason": "", "projected_usd": 3.2, "max_usd": 1.0, "credits": [], "review_required": False,
                "verdict": None, "sample": {"run": "x"}}), \
             mock.patch.object(app_server, "_start_job", lambda f, t, mode: {"state": "running"}):
            with self.assertRaises(review.ReviewError):
                app_server.start_full(self.dir, "job", {})
            with self.assertRaises(review.ReviewError):
                app_server.start_full(self.dir, "job", {"max_usd": 2})  # below the projection
            app_server.start_full(self.dir, "job", {"max_usd": 4})
        self.assertIn("max_usd = 4.00", (self.dir / "job.toml").read_text(encoding="utf-8"))
        self.assertTrue(list((self.dir / "runs" / "job" / "_spec-history").iterdir()))

    # -- the download -----------------------------------------------------------

    def test_the_download_is_the_run_as_the_review_left_it(self):
        run_dir = self.sample()
        name = run_dir.name
        app_server.save_review(self.dir, "job", name, {"row": 3, "decision": "reject"})
        app_server.save_review(self.dir, "job", name, {"row": 4, "text": "My own line"})
        file_name, text, count = app_server.export_csv(self.dir, "job", name, columns=["email", "company", "echo"])
        self.assertEqual(file_name, f"job-{name}.csv")
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0], ["email", "company", "echo"])
        self.assertEqual(count, 3)  # the rejected row is left out
        by_email = {r[0]: r for r in rows[1:]}
        self.assertEqual(by_email["p2@x.com"][2], "My own line")
        self.assertEqual(by_email["p0@x.com"][2], "CO0 SELLS THING0")
        # Kept, the rejected row has its text blank; filtered on that text, it goes.
        _, text, count = app_server.export_csv(self.dir, "job", name, skip_rejected=False)
        self.assertEqual(count, 4)
        _, text, count = app_server.export_csv(self.dir, "job", name, skip_rejected=False, filled="echo")
        self.assertEqual(count, 3)
        with self.assertRaises(review.ReviewError):
            app_server.export_csv(self.dir, "job", name, columns=["nope"])
        with self.assertRaises(review.ReviewError):
            app_server.export_csv(self.dir, "job", "")

    def test_the_download_over_http_is_an_attachment(self):
        run_dir = self.sample()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), app_server._handler(self.dir))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        url = f"http://127.0.0.1:{httpd.server_address[1]}/api/download?table=job&run={run_dir.name}&columns=company,echo"
        with urllib.request.urlopen(url) as response:
            self.assertIn("attachment", response.headers["Content-Disposition"])
            self.assertEqual(response.read().decode().splitlines()[0], "company,echo")


# The review flow's own tests run in test_review; here only the app's.
for _name in [n for n in dir(ReviewFlow) if n.startswith("test_")]:
    if not hasattr(AppServer, _name) or getattr(AppServer, _name) is getattr(ReviewFlow, _name):
        setattr(AppServer, _name, None)
