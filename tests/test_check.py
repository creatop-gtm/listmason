"""The check column type: per-row rules, batch rules, and how the runner carries them."""

import csv
import tempfile
import unittest
from pathlib import Path

from listmason import runner, spec as specs, table as tables
from listmason.cache import Cache
from listmason.columns import check
from listmason.columns.base import EMPTY, OK, SKIPPED, Context

CTX = Context()
GOOD = "Your buyers are scattered across HR, CSR, and DIB titles with no standard naming, making them hard to find at scale."


def run(text, **cfg):
    return check.run({"text": text, **cfg}, CTX)


class OneRow(unittest.TestCase):
    def test_clean_text_passes_untouched(self):
        r = run(GOOD, min_words=16, max_words=30, max_sentences=1)
        self.assertEqual((r.status, r.value, r.fields["flags"]), (OK, GOOD, ""))

    def test_empty_text_is_skipped(self):
        self.assertEqual(run("   ").status, SKIPPED)

    def test_safe_fixes(self):
        self.assertEqual(run('  "Too   many\tspaces here."  ').value, "Too many spaces here.")
        r = run("Here's the opener: Reaching SOC leaders is tough.", fix=["whitespace", "quotes", "preamble"])
        self.assertEqual((r.value, r.meta["fixed"]), ("Reaching SOC leaders is tough.", ["preamble"]))
        r = run("Five titles—CISO, CCO, audit – own it.", fix=["em_dash"])
        self.assertEqual(r.value, "Five titles, CISO, CCO, audit, own it.")
        # a quote that is part of the sentence is not a wrapper
        self.assertEqual(run('"Fast" is what they promise, and "cheap".').value, '"Fast" is what they promise, and "cheap".')

    def test_a_reply_to_the_prompt_is_blanked_with_the_reason(self):
        r = run("Thanks for sharing the research. What would you like to do with it?")
        self.assertEqual((r.status, r.value), (EMPTY, ""))
        self.assertIn("refusal", r.fields["flags"])
        self.assertIn("reply to the prompt", r.fields["notes"])

    def test_an_essay_fails_on_length_and_lines(self):
        essay = "This research describes a platform.\n\nHere is one opener:\n\n" + GOOD
        r = run(essay, max_words=25, max_sentences=1)
        self.assertEqual(r.status, EMPTY)
        self.assertEqual(r.meta["flags"], ["refusal", "length"])  # "Here is one opener" is a reply, too
        self.assertIn("over the 25 limit", r.fields["notes"])

    def test_length_bounds(self):
        self.assertIn("under the 16 minimum", run("Too short to be useful.", min_words=16).fields["notes"])
        self.assertEqual(run("One. Two. Three.", max_sentences=2).status, EMPTY)
        self.assertEqual(run("One. Two.", max_sentences=2).status, OK)

    def test_built_in_checks(self):
        for text, flag in (("**Opener:** text here", "markdown"), ("Great news \U0001F680 for you", "emoji"),
                           ("Hi {{first_name}}, you sell", "placeholder"), ("You sell [product] to", "placeholder"),
                           ("Opener: you sell things", "preamble")):
            self.assertIn(flag, run(text).meta["flags"], text)
        self.assertEqual(run("Titles—many of them.").status, OK)  # em_dash is opt-in
        self.assertEqual(run("Titles—many of them.", checks=["em_dash"]).status, EMPTY)
        self.assertEqual(run("**bold**", checks=[]).status, OK)

    def test_banned_words_match_whole_words_only(self):
        self.assertEqual(run("We maintain the lead.", banned=["ai", "leadgen"]).status, OK)
        r = run("You Leverage AI daily.", banned=["leverage", "ai"])
        self.assertEqual((r.status, r.fields["notes"]), (EMPTY, "banned: leverage, ai"))

    def test_named_rules(self):
        r = run("Only about 4,800 firms exist.", rules={"guessed_number": r"\babout [\d,]+\b", "hedge": r"\bprobably\b"})
        self.assertEqual(r.meta["flags"], ["guessed_number"])
        self.assertIn("about 4,800", r.fields["notes"])

    def test_not_starting(self):
        r = run("“You're selling CI/CD to dev teams.", fix=[], not_starting=["You're selling", "You sell"])
        self.assertEqual(r.meta["flags"], ["opening"])
        self.assertEqual(run("Selling CI/CD to dev teams.", not_starting=["You sell"]).status, OK)

    def test_on_fail_keep_leaves_the_text_and_still_flags(self):
        r = run("**bold**", on_fail="keep")
        self.assertEqual((r.status, r.value, r.fields["flags"]), (OK, "**bold**", "markdown"))

    def test_validate(self):
        self.assertEqual(check.validate({"text": "{{x}}", "name": "a", "type": "check", "max_words": 30}, CTX), [])
        bad = check.validate({"fix": ["polish"], "checks": ["vibes"], "min_words": 40, "max_words": 30,
                              "rules": {"r": "("}, "max_same_opening": 2, "on_fail": "delete", "typo": 1}, CTX)
        for needle in ("text is required", "fix: unknown polish", "checks: unknown vibes", "above max_words",
                       "rules.r is not a valid", "max_same_opening", "on_fail", "unknown key 'typo'"):
            self.assertTrue(any(needle in p for p in bad), needle)

    def test_never_raises(self):
        self.assertEqual(check.run({"text": 12345, "rules": {"r": "("}, "banned": [None]}, CTX).status, OK)


class WholeBatch(unittest.TestCase):
    def batch(self, rows, **cfg):
        cfgs = [None if text is None else {"text": text, "company": company, **cfg} for text, company in rows]
        results = [check.Result.skipped("x") if c is None else check.run(c, CTX) for c in cfgs]
        return check.batch(cfgs, results, CTX)

    def test_duplicates_are_blanked_on_every_row_that_has_them(self):
        out = self.batch([(GOOD, "A"), (GOOD.upper(), "B"), ("Something else entirely here.", "C"), (None, "D")])
        self.assertEqual([r.status for r in out], [EMPTY, EMPTY, OK, SKIPPED])
        self.assertIn("same text is on 2 rows", out[0].fields["notes"])
        self.assertEqual(self.batch([(GOOD, "A"), (GOOD, "B")], duplicates=False)[0].status, OK)

    def test_a_row_naming_another_rows_company_is_caught(self):
        out = self.batch([("Selling to the teams Mobicove already serves is hard.", "Retakely"),
                          ("Reaching mobile leads is hard.", "Mobicove"),
                          ("Retakely buyers are scattered.", "Retakely"),
                          ("The beacon against noise is a clean list.", "Eventorly"), ("x y z", "Beacon")])
        self.assertEqual(out[0].meta["flags"], ["foreign_company"])
        self.assertIn("Mobicove", out[0].fields["notes"])
        self.assertEqual(out[2].status, OK)      # its own company
        self.assertEqual(out[3].status, OK)      # "beacon" as an ordinary lowercase noun

    def test_formulaic_openings_warn_but_do_not_blank(self):
        rows = [(f"You're selling product {i} to teams that are hard to reach.", f"Co{i}") for i in range(6)]
        rows += [("Reaching SOC leaders is tough when they are buried in pitches.", "X"),
                 ("Most CIOs get pitched by dozens of providers every month.", "Y")]
        out = self.batch(rows, max_same_opening=0.5)
        self.assertEqual([r.status for r in out], [OK] * 8)
        self.assertEqual(out[0].meta["flags"], ["formulaic"])
        self.assertIn("6 of 8 rows open with \"you're selling\"", out[0].fields["notes"])
        self.assertEqual(out[6].meta["flags"], [])
        # promoted to a hard flag when the spec says so
        hard = self.batch(rows, max_same_opening=0.5, warn_only=[])
        self.assertEqual(hard[0].status, EMPTY)
        # under the share, or fewer than three rows: nothing
        self.assertEqual(self.batch(rows, max_same_opening=0.8)[0].meta["flags"], [])

    def test_repeated_phrases_anywhere_in_the_line_warn_but_do_not_blank(self):
        rows = [("Mobile leads are spread across teams with no clean list.", "A"),
                ("Bank buyers sit in three departments and no clean list exists.", "B"),
                ("A clean list of claims teams is hard to build.", "C"),
                ("Reaching SOC leaders is tough when they are buried in pitches.", "D")]
        out = self.batch(rows, max_same_phrase=0.5)
        self.assertEqual([r.status for r in out], [OK] * 4)
        self.assertEqual(out[0].meta["flags"], ["repeated_phrase"])
        self.assertIn('"clean list" (3)', out[0].fields["notes"])
        self.assertEqual(out[3].meta["flags"], [])
        # phrases of only common words never count, however often they appear
        common = [(f"Product {i} is one of the best of the lot.", f"Co{i}") for i in range(4)]
        self.assertTrue(all('"of the"' not in r.fields["notes"] for r in self.batch(common, max_same_phrase=0.5)))
        # longer phrases, a higher share, and a hard flag when the spec says so
        self.assertEqual(self.batch(rows, max_same_phrase=0.5, phrase_words=3)[0].meta["flags"], [])
        self.assertEqual(self.batch(rows, max_same_phrase=0.8)[0].meta["flags"], [])
        self.assertEqual(self.batch(rows, max_same_phrase=0.5, warn_only=[])[0].status, EMPTY)

    def test_phrase_settings_are_validated(self):
        self.assertTrue(check.validate({"text": "{{x}}", "max_same_phrase": 2}, CTX))
        self.assertTrue(check.validate({"text": "{{x}}", "phrase_words": 0}, CTX))
        self.assertEqual(check.validate({"text": "{{x}}", "max_same_phrase": 0.25, "phrase_words": 3}, CTX), [])

    def test_batch_keeps_the_per_row_flags(self):
        out = self.batch([("**Bold** and the same.", "A"), ("**Bold** and the same.", "B")])
        self.assertEqual(out[0].meta["flags"], ["markdown", "duplicate"])


class InARun(unittest.TestCase):
    def test_the_runner_writes_flags_counts_them_and_reruns_the_batch_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "list.csv").write_text(
                "email,company,draft\n"
                f'a@x.com,Alpha,"{GOOD}"\n'
                f'b@x.com,Beta,"{GOOD}"\n'
                'c@x.com,Gamma,"Thanks for sharing the research. What would you like to do with it?"\n'
                "d@x.com,Delta,Reaching plant managers across regional sites is hard without a clean list to work from today.\n"
                "e@x.com,Epsilon,\n", encoding="utf-8")
            (tmp / "job.toml").write_text(
                'key = "email"\n[[column]]\nname = "opener"\ntype = "check"\ntext = "{{draft}}"\n'
                'company = "{{company}}"\nmin_words = 10\nmax_words = 30\nmax_sentences = 1\n', encoding="utf-8")
            spec, table = specs.load(tmp / "job.toml"), tables.read(tmp / "list.csv")
            registry = {"check": check}
            self.assertEqual(specs.check(spec, table, registry, CTX), [])
            cache = Cache(tmp / "cache.sqlite")
            for _ in range(2):  # the second run is served from the cache, and batch rules must still apply
                summary = runner.execute(spec, table, registry, Context(), cache, mode="run",
                                         out_root=tmp / "runs", quiet=True)
                with open(summary["output_csv"], encoding="utf-8") as handle:
                    rows = list(csv.DictReader(handle))
                self.assertEqual(summary["new_columns"], ["opener", "opener_flags", "opener_notes"])
                self.assertEqual([r["opener"] != "" for r in rows], [False, False, False, True, False])
                self.assertEqual(rows[0]["opener_flags"], "duplicate")
                self.assertEqual(rows[2]["opener_flags"], "refusal, length")
                self.assertEqual(rows[4]["opener_flags"], "")
                column = summary["columns"][0]
                self.assertEqual((column["ok"], column["empty"], column["skipped"]), (1, 3, 1))
                self.assertEqual({f["flag"]: f["count"] for f in column["flags"]},
                                 {"duplicate": 2, "refusal": 1, "length": 1})
            self.assertEqual(summary["columns"][0]["cached"], 4)
            cache.close()


if __name__ == "__main__":
    unittest.main()
