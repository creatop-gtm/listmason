"""The name_email column: does the address belong to the person named."""

import unittest

from listmason.columns import name_email
from listmason.columns.base import Context, OK, SKIPPED


class NameEmail(unittest.TestCase):
    def test_the_verdicts(self):
        cases = [
            ("jane.doe@acme.com", "Jane", "Doe", "match"),
            ("jdoe@acme.com", "Jane", "Doe", "match"),
            ("jane@acme.com", "Jane", "Doe", "match"),
            ("jose@acme.com", "José", "García", "match"),
            ("maryann.s@acme.com", "Mary Ann", "Smith", "match"),
            ("jd@acme.com", "Jane", "Doe", "partial"),
            ("jd2@acme.com", "Jane", "Doe", "partial"),
            ("info@acme.com", "Jane", "Doe", "generic"),
            ("sales@acme.com", "Jane", "Doe", "generic"),
            ("mike.jones@acme.com", "Sarah", "Lee", "no match"),
            # From a real list: short forms, an initial with the last name, a changed last name.
            ("steve@acme.com", "Steven", "Robert", "match"),
            ("matt@acme.com", "Matthew", "Van Buskirk", "match"),
            ("mikem@acme.com", "Michael", "Mullins", "match"),
            ("eglas@acme.com", "Elizabeth", "Glasbrenner", "match"),
            ("gdh@acme.com", "Garret", "Houts", "partial"),
            ("cyork@acme.com", "Catherine", "Powers", "partial"),
            ("kevin@acme.com", "Pinhas", "Cohen", "no match"),
        ]
        for email, first, last, want in cases:
            with self.subTest(email=email):
                self.assertEqual(name_email.judge(email, first, last)[0], want)

    def test_run_and_skips(self):
        r = name_email.run({"email": "mike@acme.com", "first_name": "Sarah", "last_name": "Lee"}, Context())
        self.assertEqual((r.status, r.value), (OK, "no match"))
        self.assertIn("mike@", r.fields["reason"])
        self.assertEqual(name_email.run({"email": "", "first_name": "A"}, Context()).status, SKIPPED)
        self.assertEqual(name_email.run({"email": "a@b.co", "first_name": " "}, Context()).status, SKIPPED)
        self.assertTrue(name_email.validate({"email": "{{email}}"}, Context()))
        self.assertEqual(name_email.validate({"email": "{{email}}", "first_name": "{{first_name}}"}, Context()), [])


if __name__ == "__main__":
    unittest.main()
