"""Your own providers and sending tools: the folders in ~/.listmason, keys saved from
the app, and a home-made sending plug-in sending under the same rules as the shipped ones."""

import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from listmason import app_server, cli, env, providers as P, senders
from listmason.review import ReviewError

PLUGIN = '''
from listmason.senders import SendError

NAME = "postbox"
LABEL = "Postbox"
CAMPAIGN = "list"
CONTACT = "subscriber"
ID_FIELD = "profile_url"
ACCOUNT_KEYS = {"key": "the key", "team": "the team id"}
NOTES = "People already on the list are skipped"
TESTED = ""
SENT = []


def record(row, mapping, variables):
    out = {"profile_url": row.get("linkedin", ""), "name": row.get("first_name", "")}
    out["vars"] = {v: row.get(v, "") for v in variables}
    return {k: v for k, v in out.items() if v}


def check(key, account, campaign, variables):
    if key != "pb-key":
        raise SendError("Postbox refused the key")
    if account.get("team") != "t1":
        raise SendError("the key reaches another team; nothing was sent")
    return {"workspace": {"id": "t1", "name": "First team"},
            "campaign": {"id": campaign, "name": "Spring list", "status": 0, "status_name": "draft"}}


def send(records, key, campaign, target, options):
    new = [r for r in records if r["profile_url"] not in {s["profile_url"] for s in SENT}]
    SENT.extend(new)
    return {"added": len(new), "already": len(records) - len(new), "ids": [r["profile_url"] for r in new],
            "summary": f"{len(new)} added, {len(records) - len(new)} already on the list"}
'''


class Plugins(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.env = mock.patch.dict(os.environ, {"LISTMASON_HOME": str(self.home), "LISTMASON_ROOT": str(self.root)})
        self.env.start()
        self.addCleanup(self.env.stop)

    def listmason(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([*argv, "--json"])
        return code, json.loads(out.getvalue())

    # ------------------------------------------------------------- providers

    def test_your_own_provider_folder_is_read_and_wins_over_a_shipped_file(self):
        path = P.new_file("acme")
        self.assertEqual(path.parent, self.home / "providers")
        self.assertIn("acme", P.names())
        self.assertEqual(P.problems(P.load("acme")), [])
        self.assertEqual(P.summary(P.load("acme"))["source"], "yours")
        with self.assertRaises(P.ProviderError):
            P.new_file("acme")  # never overwritten
        mine = self.home / "providers" / "blitz.toml"
        mine.write_text((P.SHIPPED / "blitz.toml").read_text().replace('name = "Blitz"', 'name = "My Blitz"'))
        self.assertEqual(P.load("blitz")["name"], "My Blitz")
        self.assertEqual(P.summary(P.load("blitz"))["source"], "yours")

    def test_a_verifier_file_starts_clean_too(self):
        P.new_file("checky", "verify")
        self.assertEqual(P.problems(P.load("checky")), [])

    def test_the_providers_command_starts_a_file(self):
        code, out = self.listmason("providers", "--new", "Some Tool")
        self.assertEqual(code, 0)
        self.assertTrue(Path(out["path"]).as_posix().endswith("providers/some_tool.toml"))

    def test_a_key_saved_from_the_app(self):
        saved = app_server.save_key({"name": "BLITZ_API_KEY", "value": " abc123 "})
        path = Path(saved["where"])
        self.assertEqual(path, self.home / ".env")
        app_server.save_key({"name": "BLITZ_API_KEY", "value": "def456"})
        self.assertEqual(path.read_text(), "BLITZ_API_KEY=def456\n")
        if os.name != "nt":  # Windows has no such mode; the user folder itself is private
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(env._parse(path)["BLITZ_API_KEY"], "def456")
        self.assertNotIn("def456", json.dumps(saved))
        with self.assertRaises(ReviewError):
            app_server.save_key({"name": "PATH", "value": "x"})  # only keys a provider asks for
        with self.assertRaises(ReviewError):
            app_server.save_key({"name": "BLITZ_API_KEY", "value": "a\nb"})

    # ------------------------------------------------------------- senders

    def test_shipped_senders_load(self):
        tools = senders.registry()
        self.assertEqual(list(tools)[:2], ["apollo", "instantly"])
        self.assertEqual(senders.broken(), {})

    def test_a_broken_plugin_is_reported_not_loaded(self):
        (self.home / "senders").mkdir(parents=True)
        (self.home / "senders" / "bad.py").write_text("NAME = 'bad'\n")
        self.assertNotIn("bad", senders.registry())
        self.assertIn("missing", senders.broken()["bad"])

    def test_the_senders_command_starts_a_plugin_that_loads(self):
        code, out = self.listmason("senders", "--new", "smartlead")
        self.assertEqual(code, 0)
        self.assertIn("smartlead", senders.registry())
        self.assertEqual(senders.info(senders.load("smartlead"))["source"], "yours")

    def test_your_own_sending_tool_sends_under_the_same_rules(self):
        (self.home / "senders").mkdir(parents=True)
        (self.home / "senders" / "postbox.py").write_text(PLUGIN)
        made = app_server.create_table(self.root, "leads", "leads.csv",
                                       "first_name,linkedin,tier\nAna,https://li/ana,a\nBo,https://li/bo,b\nCy,,a\n")
        spec = self.root / made["spec"]
        spec.write_text(spec.read_text() + '\n[send.postbox]\nto = "mine"\ncampaign = "L1"\n'
                        + '\n[[column]]\nname = "clean"\ntype = "normalize"\ntext = "{{first_name}}"\n')
        (self.root / "_send.toml").write_text('[postbox.mine]\nname = "Mine"\nteam = "t1"\nkey = "{{env.PB_KEY}}"\n')
        with mock.patch.dict(os.environ, {"PB_KEY": "pb-key"}):
            self.listmason("run", "leads", "--skip-sample")
            code, plan = self.listmason("send", "leads", "--where", "tier=a")
            self.assertEqual((code, plan["sent"], plan["rows"], plan["without_email"]), (0, False, 1, 1))
            self.assertEqual(plan["platform_name"], "Postbox")
            self.assertEqual(plan["tool"]["id_field"], "profile_url")
            code, sent = self.listmason("send", "leads", "--where", "tier=a", "--words", "Send them")
            self.assertEqual((code, sent["added"]), (0, 1))
            code, again = self.listmason("send", "leads", "--where", "tier=a", "--words", "again")
            self.assertEqual(again["added"], 0)
            log = app_server._sent_log(self.root, "leads", plan["run"])
            self.assertEqual([e["words"] for e in log], ["Send them", "again"])
            self.assertEqual(log[0]["ids"], ["https://li/ana"])
            with self.assertRaises(ReviewError):
                app_server.send_rows(self.root, "leads", {})  # never without the owner's word
        with mock.patch.dict(os.environ, {"PB_KEY": "wrong"}):
            code, out = self.listmason("send", "leads", "--words", "yes")
            self.assertEqual(code, 1)
            self.assertIn("refused the key", json.dumps(out))


if __name__ == "__main__":
    unittest.main()
