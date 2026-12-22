"""Sending a run's rows to Apollo and to Instantly. No network: both are fake transports
that behave as the real APIs did in live tests."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from listmason import app_server, cli, send_apollo
from listmason import send_instantly as send

WS = "0000aaaa-0000-0000-0000-000000000001"
CAMPAIGN = "0000bbbb-0000-0000-0000-000000000002"
KEY = "instantly-test-key-SECRET"


class FakeInstantly:
    def __init__(self, workspace=WS):
        self.workspace = workspace
        self.added: list[dict] = []
        self.keys: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert not request.headers["user-agent"].startswith("python")
        path = request.url.path
        if path == "/api/v2/workspaces/current":
            return httpx.Response(200, json={"id": self.workspace, "name": "Test workspace"})
        if path == f"/api/v2/campaigns/{CAMPAIGN}":
            return httpx.Response(200, json={"id": CAMPAIGN, "name": "Test campaign", "status": 0})
        if path.startswith("/api/v2/campaigns/"):
            return httpx.Response(404, json={"message": "not found"})
        if path == "/api/v2/leads/add":
            body = json.loads(request.content)
            if body["idempotency_key"] in self.keys:  # a retry adds nothing again
                return httpx.Response(200, json={"leads_uploaded": 0, "total_sent": len(body["leads"]),
                                                 "duplicated_leads": len(body["leads"]), "created_leads": []})
            self.keys.add(body["idempotency_key"])
            self.added += body["leads"]
            return httpx.Response(200, json={
                "status": "success", "total_sent": len(body["leads"]), "leads_uploaded": len(body["leads"]),
                "skipped_count": 0, "in_blocklist": 0, "duplicated_leads": 0, "invalid_email_count": 0,
                "duplicate_email_count": 0,
                "created_leads": [{"id": f"lead-{i}", "email": x["email"], "index": i} for i, x in enumerate(body["leads"])]})
        return httpx.Response(404)


class Send(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        made = app_server.create_table(self.root, "leads", "leads.csv",
                                       "email,first_name,company,title,tier\n"
                                       "ana@acme.com,Ana,Acme Inc.,CEO,a\nbo@beta.io,Bo,Beta LLC,CTO,b\n"
                                       "cy@gamma.co,Cy,Gamma Corp,COO,a\n,No,Email Co,CFO,a\n")
        spec = self.root / made["spec"]
        spec.write_text(spec.read_text(encoding="utf-8")
                        + '\n[send.instantly]\nto = "test"\ncampaign = "' + CAMPAIGN + '"\nvariables = ["company_clean"]\n'
                        + 'map = { company_name = "company_clean" }\n'
                        + '\n[[column]]\nname = "company_clean"\ntype = "normalize"\ntext = "{{company}}"\n',
                        encoding="utf-8")
        (self.root / "_send.toml").write_text(
            f'[instantly.test]\nname = "Test"\nworkspace = "{WS}"\nkey = "{{{{env.INSTANTLY_TEST_KEY}}}}"\n', encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {"INSTANTLY_TEST_KEY": KEY, "LISTMASON_HOME": str(self.root / "home"),
                                                "LISTMASON_ROOT": str(self.root)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.listmason("run", "leads", "--skip-sample")
        self.fake = FakeInstantly()
        real = httpx.Client
        patcher = mock.patch.object(send.httpx, "Client", lambda: real(transport=httpx.MockTransport(self.fake)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def listmason(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([*argv, "--json"])
        return code, json.loads(out.getvalue())

    def test_an_address_a_waterfall_found_is_the_one_sent_and_only_when_safe(self):
        from listmason.columns import waterfall
        from listmason.columns.base import Result
        made = app_server.create_table(self.root, "found", "found.csv", "company\nAcme\nBeta\nGamma\n")
        spec = self.root / made["spec"]
        spec.write_text(spec.read_text(encoding="utf-8")
                        + '\n[send.instantly]\nto = "test"\ncampaign = "' + CAMPAIGN + '"\n'
                        + '\n[[column]]\nname = "work_email"\ntype = "waterfall"\njob = "work_email"\n'
                        'inputs = { company = "{{company}}" }\nsteps = ["blitz.work_email"]\nverify = "debounce"\ncost_per_check = 0.001\n', encoding="utf-8")
        checks = {"Acme": "safe", "Beta": "risky"}

        def found(cfg, ctx):
            name = cfg["inputs"]["company"]
            if name not in checks:
                return Result.empty()
            return Result.ok(f"ana@{name.lower()}.example", fields={"found_by": "Blitz", "check": checks[name]})

        with mock.patch.object(waterfall, "run", found), mock.patch.object(waterfall, "validate", lambda cfg, ctx: []):
            code, _ = self.listmason("run", "found", "--skip-sample")
        self.assertEqual(code, 0)
        plan = app_server.send_plan(self.root, "found")
        self.assertEqual((plan["map"]["email"], plan["where"]), ("work_email", {"work_email_check": ["safe"]}))
        self.assertEqual([p["email"] for p in plan["preview"]], ["ana@acme.example"])
        # The risky ones go only when somebody says so.
        plan = app_server.send_plan(self.root, "found", {"where": {"work_email_check": ["safe", "risky"]}})
        self.assertEqual(plan["rows"], 2)

    def test_a_plan_sends_nothing_and_the_owners_words_send_once(self):
        code, plan = self.listmason("send", "leads", "--where", "tier=a")
        self.assertEqual((code, plan["sent"], plan["rows"], plan["without_email"]), (0, False, 2, 1))
        self.assertEqual(plan["target"]["campaign"]["status_name"], "draft")
        self.assertEqual(plan["preview"][0], {"email": "ana@acme.com", "first_name": "Ana", "company_name": "Acme",
                                              "job_title": "CEO", "custom_variables": {"company_clean": "Acme"}})
        self.assertEqual(self.fake.added, [])

        code, sent = self.listmason("send", "leads", "--where", "tier=a", "--words", "Yes, send them")
        self.assertEqual((code, sent["leads_uploaded"]), (0, 2))
        self.assertEqual([x["email"] for x in self.fake.added], ["ana@acme.com", "cy@gamma.co"])
        code, again = self.listmason("send", "leads", "--where", "tier=a", "--words", "again")
        self.assertEqual((again["leads_uploaded"], len(self.fake.added)), (0, 2))  # the same rows never go twice

        run = app_server.send_plan(self.root, "leads", {})["run"]
        log = app_server._sent_log(self.root, "leads", run)
        self.assertEqual([e["words"] for e in log], ["Yes, send them", "again"])
        self.assertEqual(log[0]["ids"][0], {"id": "lead-0", "email": "ana@acme.com"})
        self.assertNotIn(KEY, json.dumps(log))

    def test_a_row_whose_text_a_check_blanked_waits_for_a_person(self):
        """The check blanks Bo's line: neither the blank nor the blocked draft may go out unread."""
        made = app_server.create_table(self.root, "lines", "lines.csv",
                                       "email,first_name,company,opener\nana@acme.com,Ana,Acme,A second site is a lot to fill.\n"
                                       "bo@beta.io,Bo,Beta,Your report is game-changing.\n")
        spec = self.root / made["spec"]
        spec.write_text(spec.read_text(encoding="utf-8")
                        + '\n[send.instantly]\nto = "test"\ncampaign = "' + CAMPAIGN + '"\nvariables = ["copy_check"]\n'
                        + '\n[[column]]\nname = "copy_check"\ntype = "check"\ntext = "{{opener}}"\nbanned = ["game-changing"]\n', encoding="utf-8")
        self.listmason("run", "lines", "--skip-sample")
        run = app_server.send_plan(self.root, "lines")["run"]
        bo = next(r["row"] for r in app_server.run_payload(self.root, "lines", run)["rows"] if r["inputs"]["first_name"] == "Bo")

        def goes(variable):
            plan = app_server.send_plan(self.root, "lines", {"variables": [variable]})
            return plan["rows"], plan.get("blanked"), {p["first_name"]: p.get("custom_variables", {}).get(variable) for p in plan["preview"]}

        for variable in ("copy_check", "opener"):
            self.assertEqual(goes(variable), (1, 1, {"Ana": "A second site is a lot to fill."}), variable)
        code, sent = self.listmason("send", "lines", "--words", "Yes, send them")
        self.assertEqual((code, [x["email"] for x in self.fake.added]), (0, ["ana@acme.com"]))

        # Approved as it stands: the draft may go, since a person read it, but a blank still has nothing to say.
        app_server.save_review(self.root, "lines", run, {"row": bo, "decision": "approve"})
        self.assertEqual(goes("opener"), (2, 0, {"Ana": "A second site is a lot to fill.", "Bo": "Your report is game-changing."}))
        self.assertEqual(goes("copy_check")[:2], (1, 1))
        # Rewritten: the person's own words go.
        app_server.save_review(self.root, "lines", run, {"row": bo, "decision": "", "text": "Your report was worth reading."})
        self.assertEqual(goes("copy_check"), (2, 0, {"Ana": "A second site is a lot to fill.", "Bo": "Your report was worth reading."}))
        # Rejected: out, and not counted as blanked.
        app_server.save_review(self.root, "lines", run, {"row": bo, "decision": "reject"})
        self.assertEqual(goes("copy_check")[:2], (1, 0))

    def test_somebody_rejected_in_the_sample_is_not_sent_after_the_full_run(self):
        made = app_server.create_table(self.root, "early", "early.csv", "email,first_name,opener\nana@acme.com,Ana,A second site is a lot to fill.\n"
                                       "bo@beta.io,Bo,Who fills the new hall?\n")
        spec = self.root / made["spec"]
        spec.write_text(spec.read_text(encoding="utf-8")
                        + '\n[send.instantly]\nto = "test"\ncampaign = "' + CAMPAIGN + '"\nvariables = ["copy_check"]\n'
                        + '\n[[column]]\nname = "copy_check"\ntype = "check"\ntext = "{{opener}}"\n', encoding="utf-8")
        self.listmason("sample", "early")
        sample = next(t for t in app_server.workspace(self.root)["tables"] if t["name"] == "early")["runs"][0]["id"]
        bo = next(r["row"] for r in app_server.run_payload(self.root, "early", sample)["rows"] if r["inputs"]["first_name"] == "Bo")
        app_server.save_review(self.root, "early", sample, {"row": bo, "decision": "reject"})
        code, _ = self.listmason("run", "early", "--skip-sample")
        self.assertEqual(code, 0)
        for variable in ("copy_check", "opener"):  # neither the blank nor the text that was rejected
            plan = app_server.send_plan(self.root, "early", {"variables": [variable]})
            self.assertEqual((plan["rows"], plan.get("blanked"), [p["first_name"] for p in plan["preview"]]), (1, 1, ["Ana"]), variable)

    def test_text_a_check_only_flags_is_still_sent(self):
        made = app_server.create_table(self.root, "kept", "kept.csv", "email,first_name,opener\nbo@beta.io,Bo,Your report is game-changing.\n")
        spec = self.root / made["spec"]
        spec.write_text(spec.read_text(encoding="utf-8")
                        + '\n[send.instantly]\nto = "test"\ncampaign = "' + CAMPAIGN + '"\nvariables = ["copy_check"]\n'
                        + '\n[[column]]\nname = "copy_check"\ntype = "check"\ntext = "{{opener}}"\nbanned = ["game-changing"]\non_fail = "keep"\n', encoding="utf-8")
        self.listmason("run", "kept", "--skip-sample")
        plan = app_server.send_plan(self.root, "kept")
        self.assertEqual((plan["rows"], plan.get("blanked")), (1, 0))

    def test_a_key_for_another_workspace_sends_nothing(self):
        self.fake.workspace = "someone-elses-workspace"
        code, out = self.listmason("send", "leads", "--words", "yes")
        self.assertEqual(code, 1)
        self.assertIn("not the one this table names", out["problems"][0])
        self.assertEqual(self.fake.added, [])

    def test_the_app_needs_the_click(self):
        with self.assertRaises(app_server.ReviewError):
            app_server.send_rows(self.root, "leads", {})
        code, out = self.listmason("send", "leads", "--campaign", "0000cccc-0000-0000-0000-000000000009")
        self.assertEqual(code, 1)
        self.assertIn("404", out["problems"][0])
        self.assertEqual(send.variable_name("Company name!"), "Company_name")


SEQ = "6b0000000000000000000001"
MAILBOX_ID = "6a0000000000000000000002"
FIELD_ID = "6c0000000000000000000003"
AKEY = "apollo-test-key-SECRET"


class FakeApollo:
    """Apollo as the live test found it: create with run_dedupe matches by email and
    updates nothing; bulk_update changes only what it is sent; enrolling twice skips."""

    def __init__(self, mailbox="sender@send.example", sequence_archived=False):
        self.mailbox, self.archived = mailbox, sequence_archived
        self.contacts: dict[str, dict] = {}  # email -> stored contact
        self.enrolled: list[str] = []
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == AKEY
        path = request.url.path.removeprefix("/api/v1")
        self.calls.append(f"{request.method} {path}")
        body = json.loads(request.content) if request.content else {}
        if path == "/email_accounts":
            return httpx.Response(200, json={"email_accounts": [{"id": MAILBOX_ID, "email": self.mailbox, "active": True}]})
        if path == f"/emailer_campaigns/{SEQ}":
            return httpx.Response(200, json={"emailer_campaign": {"id": SEQ, "name": "Test sequence", "active": False,
                                                                  "archived": self.archived}})
        if path.startswith("/emailer_campaigns/") and request.method == "GET":
            return httpx.Response(404, json={"error": "not found"})
        if path == "/typed_custom_fields":
            return httpx.Response(200, json={"typed_custom_fields": [
                {"id": FIELD_ID, "name": "Company Clean", "modality": "contact"},
                {"id": "6d0000000000000000000004", "name": "company_clean", "modality": "account"}]})
        if path == "/contacts/bulk_create":
            assert body["run_dedupe"] is True and len(body["contacts"]) <= 100
            created, existing = [], []
            for c in body["contacts"]:
                email = c["email"].lower()
                if email in self.contacts:
                    existing.append(self.contacts[email])  # returned as it was: not updated
                else:
                    stored = {**c, "id": f"c{len(self.contacts):04d}", "email": email}
                    self.contacts[email] = stored
                    created.append(stored)
            return httpx.Response(200, json={"created_contacts": created, "existing_contacts": existing})
        if path == "/contacts/bulk_update":
            by_id = {c["id"]: c for c in self.contacts.values()}
            for a in body["contact_attributes"]:
                by_id[a["id"]]["typed_custom_fields"] = {**by_id[a["id"]].get("typed_custom_fields", {}),
                                                         **a["typed_custom_fields"]}
            return httpx.Response(200, json={"contacts": [by_id[a["id"]] for a in body["contact_attributes"]]})
        if path == f"/emailer_campaigns/{SEQ}/add_contact_ids":
            assert body["send_email_from_email_account_id"] == MAILBOX_ID
            added = [i for i in body["contact_ids"] if i not in self.enrolled]
            skipped = {i: "contacts_active_in_other_campaigns" for i in body["contact_ids"] if i in self.enrolled}
            self.enrolled += added
            return httpx.Response(200, json={"contacts": [{"id": i} for i in added], "skipped_contact_ids": skipped})
        return httpx.Response(404)


class SendApollo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        made = app_server.create_table(self.root, "leads", "leads.csv",
                                       "email,first_name,company,title,tier\n"
                                       "ana@acme.com,Ana,Acme Inc.,CEO,a\nbo@beta.io,Bo,Beta LLC,CTO,b\n"
                                       "cy@gamma.co,Cy,Gamma Corp,COO,a\n,No,Email Co,CFO,a\n")
        self.spec = self.root / made["spec"]
        self.spec.write_text(self.spec.read_text(encoding="utf-8")
                             + '\n[send.apollo]\nto = "test"\nsequence = "' + SEQ + '"\nvariables = ["company_clean"]\n'
                             + 'map = { company_name = "company_clean" }\n'
                             + '\n[[column]]\nname = "company_clean"\ntype = "normalize"\ntext = "{{company}}"\n',
                             encoding="utf-8")
        (self.root / "_send.toml").write_text(
            '[apollo.test]\nname = "Test"\nmailbox = "Sender@send.example"\nkey = "{{env.APOLLO_TEST_KEY}}"\n\n'
            f'[instantly.test]\nname = "Test"\nworkspace = "{WS}"\nkey = "{{{{env.INSTANTLY_TEST_KEY}}}}"\n', encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {"APOLLO_TEST_KEY": AKEY, "INSTANTLY_TEST_KEY": KEY,
                                                "LISTMASON_HOME": str(self.root / "home"), "LISTMASON_ROOT": str(self.root)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.listmason("run", "leads", "--skip-sample")
        self.fake, self.instantly = FakeApollo(), FakeInstantly()
        route = lambda request: (self.fake if request.url.host == "api.apollo.io" else self.instantly)(request)
        real = httpx.Client
        patcher = mock.patch.object(send_apollo.httpx, "Client", lambda: real(transport=httpx.MockTransport(route)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def listmason(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([*argv, "--json"])
        return code, json.loads(out.getvalue())

    def test_apollo_comes_first_and_a_plan_writes_nothing(self):
        plan = app_server.send_plan(self.root, "leads", {})
        self.assertEqual((plan["platform"], plan["to"]), ("apollo", "apollo.test"))
        self.assertEqual(list(plan["profiles"]), ["apollo.test", "instantly.test"])
        self.assertEqual(plan["target"]["campaign"]["status_name"], "paused")
        self.assertEqual(plan["target"]["fields"], {"company_clean": FIELD_ID})  # matched by name, contact fields only
        self.assertEqual(plan["preview"][0], {"email": "ana@acme.com", "first_name": "Ana", "organization_name": "Acme",
                                              "title": "CEO", "fields": {"company_clean": "Acme"}})
        self.assertNotIn("POST /contacts/bulk_create", self.fake.calls)

    def test_the_owners_words_send_once_and_existing_contacts_get_their_fields(self):
        self.fake.contacts["cy@gamma.co"] = {"id": "old1", "email": "cy@gamma.co", "first_name": "Cyrus",
                                             "typed_custom_fields": {FIELD_ID: "last campaign"}}
        code, sent = self.listmason("send", "leads", "--where", "tier=a", "--words", "Send them to Apollo")
        self.assertEqual(code, 0)
        self.assertEqual((sent["created"], sent["found"], sent["updated"], sent["enrolled"], sent["skipped"]), (1, 1, 1, 2, 0))
        self.assertEqual(self.fake.contacts["cy@gamma.co"]["first_name"], "Cyrus")  # a name already there is kept
        self.assertEqual(self.fake.contacts["cy@gamma.co"]["typed_custom_fields"][FIELD_ID], "Gamma")  # the field is not
        code, again = self.listmason("send", "leads", "--where", "tier=a", "--words", "again")
        self.assertEqual((again["enrolled"], again["skipped"], len(self.fake.enrolled)), (0, 2, 2))
        self.assertEqual(again["skip_reasons"], {"contacts_active_in_other_campaigns": 2})
        self.assertEqual(len(self.fake.contacts), 2)  # no duplicates
        log = app_server._sent_log(self.root, "leads", app_server.send_plan(self.root, "leads", {})["run"])
        self.assertEqual([(e["to"], e["words"]) for e in log], [("apollo", "Send them to Apollo"), ("apollo", "again")])
        self.assertNotIn(AKEY, json.dumps(log))

    def test_a_key_for_another_account_sends_nothing(self):
        self.fake.mailbox = "someone@else.example"
        code, out = self.listmason("send", "leads", "--words", "yes")
        self.assertEqual(code, 1)
        self.assertIn("without the mailbox", out["problems"][0])
        self.assertEqual(self.fake.contacts, {})

    def test_a_missing_field_or_an_archived_sequence_stops_the_plan(self):
        code, out = self.listmason("send", "leads", "--variables", "company_clean,first_name_clean")
        self.assertIn("no contact field named first_name_clean", out["problems"][0])
        self.fake.archived = True
        code, out = self.listmason("send", "leads")
        self.assertIn("archived", out["problems"][0])

    def test_instantly_is_second_and_a_bare_name_needs_the_platform_when_both_have_it(self):
        plan = app_server.send_plan(self.root, "leads", {"to": "instantly.test", "campaign": CAMPAIGN})
        self.assertEqual((plan["platform"], plan["to"]), ("instantly", "instantly.test"))
        profiles = app_server._send_profiles(self.root)
        self.assertIn("say apollo.test or instantly.test", app_server._resolve_profile(profiles, "test")[1])

    def test_a_large_list_goes_in_batches_of_100(self):
        rows = [{"email": f"p{i}@big.example", "first_name": f"P{i}"} for i in range(1050)]
        counts = send_apollo.send(rows, AKEY, SEQ, {"mailbox_id": MAILBOX_ID, "fields": {}})
        self.assertEqual((counts["created"], counts["enrolled"]), (1050, 1050))
        self.assertEqual(self.fake.calls.count("POST /contacts/bulk_create"), 11)
        self.assertEqual(self.fake.calls.count(f"POST /emailer_campaigns/{SEQ}/add_contact_ids"), 2)


if __name__ == "__main__":
    unittest.main()
