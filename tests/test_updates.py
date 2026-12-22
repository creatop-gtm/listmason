"""The update notice: silent until it is switched on, once a day after that, and right about what is newer."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from listmason import updates


def release(tag, **more):
    return {"tag_name": tag, "draft": False, "html_url": f"{updates.REPO}/releases/tag/{tag}", **more}


class Updates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.releases, self.asked = [release("v0.1.0-alpha.1")], 0
        for patch in (mock.patch.dict(os.environ, LISTMASON_HOME=tmp.name), mock.patch.object(updates, "__version__", "0.1.0a1"),
                      mock.patch.object(updates.httpx, "get", self.answer)):
            patch.start()
            self.addCleanup(patch.stop)

    def answer(self, url, **options):
        self.asked += 1
        self.sent = (url, options)
        if isinstance(self.releases, Exception):
            raise self.releases
        return httpx.Response(200, json=self.releases, request=httpx.Request("GET", url))

    def test_nothing_is_asked_until_it_is_switched_on(self):
        self.releases = [release("v9.0.0")]
        self.assertEqual(updates.state(), {"version": "0.1.0a1", "on": False, "failed": False, "newer": "", "url": "", "welcome": True})
        self.assertEqual(self.asked, 0)
        self.assertFalse((self.home / "updates.json").exists())

    def test_a_newer_version_is_named_with_its_page(self):
        self.releases = [release("v0.1.0-alpha.1"), release("v0.1.0-alpha.2"), release("v0.3.0", draft=True), release("nightly")]
        said = updates.switch(True)
        self.assertEqual((said["newer"], said["url"]), ("0.1.0-alpha.2", f"{updates.REPO}/releases/tag/v0.1.0-alpha.2"))

    def test_this_version_or_an_older_one_is_not_news(self):
        self.assertEqual(updates.switch(True)["newer"], "")
        self.releases = []
        self.assertEqual(updates.switch(True)["newer"], "")

    def test_it_asks_once_a_day_and_says_nothing_about_the_person(self):
        updates.switch(True)
        updates.state()
        self.assertEqual(self.asked, 1)
        self.assertNotIn("0.1.0a1", json.dumps(self.sent))
        with mock.patch.object(updates.time, "time", return_value=updates.time.time() + updates.DAY + 1):
            updates.state()
        self.assertEqual(self.asked, 2)

    def test_after_the_update_the_notice_goes(self):
        self.releases = [release("v0.2.0")]
        self.assertEqual(updates.switch(True)["newer"], "0.2.0")
        with mock.patch.object(updates, "__version__", "0.2.0"):
            self.assertEqual(updates.state()["newer"], "")

    def test_no_connection_is_not_an_error(self):
        self.releases = httpx.ConnectError("offline")
        said = updates.switch(True)
        self.assertTrue(said["on"] and said["failed"])
        updates.state()
        self.assertEqual(self.asked, 1)  # not again on every page load
        self.releases = [release("v0.2.0")]
        with mock.patch.object(updates.time, "time", return_value=updates.time.time() + updates.RETRY + 1):
            self.assertEqual(updates.state()["newer"], "0.2.0")

    def test_off_forgets(self):
        self.releases = [release("v0.2.0")]
        updates.switch(True)
        self.assertEqual(updates.switch(False)["newer"], "")
        self.assertEqual(self.asked, 1)

    def test_the_welcome_is_shown_once_and_survives_the_switch(self):
        self.assertTrue(updates.state()["welcome"])
        self.assertFalse(updates.welcomed()["welcome"])
        self.assertEqual(self.asked, 0)  # closing it asks nobody anything
        updates.switch(True)
        self.assertFalse(updates.switch(False)["welcome"])

    def test_a_link_elsewhere_is_not_followed(self):
        self.releases = [release("v0.2.0", html_url="https://example.com/x")]
        self.assertEqual(updates.switch(True)["url"], f"{updates.REPO}/releases")

    def test_versions_in_order(self):
        rising = ["0.1.0-alpha.1", "0.1.0a2", "v0.1.0-beta.1", "0.1.0rc1", "0.1.0", "0.1.1", "0.2", "0.10.0", "1.0.0"]
        self.assertEqual(sorted(rising, key=updates.order), rising)
        self.assertEqual(updates.order("v0.1.0-alpha.1"), updates.order("0.1.0a1"))
        self.assertIsNone(updates.order("nightly"))


if __name__ == "__main__":
    unittest.main()
