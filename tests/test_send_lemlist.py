"""The lemlist plug-in against a pretend lemlist: what it sends, what it refuses, and
that a second send adds nobody. Names and addresses are made up."""

import json
import unittest
from unittest import mock

import httpx

from listmason import senders
from listmason.senders import SendError, lemlist

KEY = "lem-secret-key"
ACCOUNT = {"team": "tea_1", "name": "Test"}


class Lemlist(unittest.TestCase):
    def setUp(self):
        self.leads: dict[str, dict] = {}
        self.calls: list[httpx.Request] = []
        self.busy = 0
        self.client = httpx.Client(transport=httpx.MockTransport(self.answer))
        self.addCleanup(self.client.close)
        pause = mock.patch.object(lemlist.time, "sleep")
        pause.start()
        self.addCleanup(pause.stop)

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if request.headers["authorization"] != httpx.BasicAuth("", KEY)._auth_header:
            return httpx.Response(401, text=f"bad key {KEY}")
        path = request.url.path
        if path == "/api/team":
            return httpx.Response(200, json={"_id": "tea_1", "name": "Test team"})
        if path == "/api/campaigns/cam_old":
            return httpx.Response(200, json={"_id": "cam_old", "name": "Old", "status": "archived"})
        if path == "/api/campaigns/cam_1":
            return httpx.Response(200, json={"_id": "cam_1", "name": "Spring", "status": "draft"})
        if path == "/api/campaigns/cam_1/leads/":
            if self.busy:
                self.busy -= 1
                return httpx.Response(429, headers={"Retry-After": "1"})
            body = json.loads(request.content)
            if body["email"] == "bad@":
                return httpx.Response(400, text="Invalid email address")
            if body["email"] == "cy@other.example" and request.url.params.get("deduplicate"):
                return httpx.Response(409, json={"code": "LEAD_ALREADY_IN_OTHER_CAMPAIGN"})
            if body["email"] in self.leads:
                return httpx.Response(409, text="Lead already in the campaign")  # as lemlist sends it
            self.leads[body["email"]] = body
            return httpx.Response(200, json={"_id": f"lea_{len(self.leads)}"})
        return httpx.Response(404, text="Campaign not found")

    def check(self, key=KEY, account=ACCOUNT, campaign="cam_1", variables=()):
        return lemlist.check(key, account, campaign, list(variables), client=self.client)

    def send(self, rows, **options):
        records = [lemlist.record(r, {"company_name": "company_clean"}, ["opener"]) for r in rows]
        return lemlist.send(records, KEY, "cam_1", {}, options, client=self.client)

    def test_it_is_a_sending_tool(self):
        self.assertIn("lemlist", senders.registry())

    def test_a_record(self):
        row = {"email": "ann@acme.example", "first_name": "Ann", "company": "ACME INC", "company_clean": "Acme",
               "domain": "acme.example", "opener": "Saw the launch.", "title": ""}
        self.assertEqual(lemlist.record(row, {"company_name": "company_clean"}, ["opener", "missing"]),
                         {"email": "ann@acme.example", "firstName": "Ann", "companyName": "Acme",
                          "companyDomain": "acme.example", "variables": {"opener": "Saw the launch."}})

    def test_the_account_and_campaign_are_read_back(self):
        target = self.check()
        self.assertEqual(target["workspace"], {"id": "tea_1", "name": "Test team"})
        self.assertEqual(target["campaign"]["status_name"], "draft")
        self.assertEqual({c.method for c in self.calls}, {"GET"})

    def test_a_wrong_target_is_refused(self):
        for wrong, said in (({"account": {"team": "tea_2"}}, "nothing was sent"), ({"campaign": "cam_9"}, "404"),
                            ({"campaign": "cam_old"}, "archived"), ({"key": "nope"}, "refused the key"),
                            ({"variables": ["crmId"]}, "rename"), ({"variables": ["companyNote"]}, "rename"), ({"variables": ["a.b", "a$b"]}, "rename one")):
            with self.subTest(wrong), self.assertRaises(SendError) as caught:
                self.check(**wrong)
            self.assertIn(said, str(caught.exception))
            self.assertNotIn(KEY, str(caught.exception))

    def test_sending_twice_adds_nobody_twice(self):
        rows = [{"email": "ann@acme.example", "opener": "Hi"}, {"email": "Ann@acme.example"},
                {"email": "cy@other.example"}, {"email": "bad@"}]
        first = self.send(rows)
        self.assertEqual((first["added"], first["in_another_campaign"], len(first["refused"])), (1, 1, 1))
        self.assertEqual(self.leads["ann@acme.example"], {"email": "ann@acme.example", "opener": "Hi"})
        again = self.send(rows)
        self.assertEqual((again["added"], again["already_in_campaign"]), (0, 1))

    def test_the_other_campaign_rule_can_be_turned_off(self):
        self.assertEqual(self.send([{"email": "cy@other.example"}], skip_if_in_workspace=False)["added"], 1)

    def test_a_busy_lemlist_is_asked_again(self):
        self.busy = 2
        self.assertEqual(self.send([{"email": "ann@acme.example"}])["added"], 1)

    def test_paid_extras_are_never_asked_for(self):
        self.send([{"email": "ann@acme.example"}])
        self.assertEqual(set(self.calls[-1].url.params), {"updateStrategy", "deduplicate"})


if __name__ == "__main__":
    unittest.main()
