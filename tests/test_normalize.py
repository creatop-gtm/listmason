"""The normalize column type: company names the way a person writes them."""

import unittest

from listmason.columns import normalize, registry
from listmason.columns.base import EMPTY, OK, SKIPPED, Context

CASES = [
    # Shapes taken from real Clay tables, where Clay's own step agreed. The names are made up.
    ("Norvale Plastics, Inc.", "Norvale Plastics"),
    ("Tessel Plastics, LLC", "Tessel Plastics"),
    ("Hadley Corporation", "Hadley"),
    ("Wexmoor Tool Company", "Wexmoor Tool"),
    ("Riverton Civic League (RCL)", "Riverton Civic League"),
    ("Food Bank of Pine County (Ohio)", "Food Bank of Pine County"),
    ("BVS - Board of Veterinary Standards", "BVS"),
    ("SUMMIT EQUIPMENT LLC", "Summit Equipment"),
    ("KR Plastics - Total Display Solution", "KR Plastics"),
    ("Novara Plastix®", "Novara Plastix"),
    ("PartsDepot.com", "PartsDepot"),
    ("Go.AI", "Go.AI"),
    ("Go.ai", "Go.ai"),
    ("The Haven of Marlow, Inc.", "The Haven of Marlow"),
    # Where Clay was wrong and this is not.
    ("HRS, Inc.", "HRS"),
    ("The Gasket Group", "The Gasket Group"),
    ("Vale Technologies", "Vale Technologies"),
    ("J.R. Mercer Company, Inc.", "J.R. Mercer"),
    ("DELMAR PROTOTYPES AND COMPOSITES, INC", "Delmar Prototypes and Composites"),
    # A tagline or an owner after the name, from a real list. The names are made up.
    ("Tablo: Restaurant Inventory Management, a Meal Ledger portfolio product", "Tablo"),
    ("scanNext, a division of Digital Ledger", "scanNext"),
    ("Bay4D powered by Auto Margin Masters", "Bay4D"),
    ("GreenRoute Powered by Wavelane", "GreenRoute"),
    ("xyPOS by Xy Global Systems", "xyPOS"),
    ("VIA Ledger Systems, an ANTEK", "VIA Ledger Systems"),
    ("Maps by Hand", "Maps by Hand"),
    ("Stand By Me Inc.", "Stand By Me"),
    ("Plausive Insights OÜ", "Plausive Insights"),
    ("Byte by Byte Computer Consulting", "Byte by Byte Computer Consulting"),
    ("Logix (OTCQX: LGIX)", "Logix"),
    ("Quillwork Compute (acquired by The Harbor Group)", "Quillwork Compute"),
    ("LEGACY: Apex Ledger Solutions, LLC", "LEGACY: Apex Ledger Solutions"),
    ("IROX- Powered by BRYCE", "IROX"),
    ("Trade Ledger, A Trimline Company", "Trade Ledger"),
    # Edges.
    ("Smith & Co.", "Smith"),
    ("Inc", "Inc"),
    ("  Acme   Robotics  ", "Acme Robotics"),
]


class Names(unittest.TestCase):
    def test_cases(self):
        for raw, want in CASES:
            with self.subTest(raw=raw):
                self.assertEqual(normalize.company(raw), want)


class Column(unittest.TestCase):
    def test_run(self):
        ctx = Context()
        self.assertEqual(normalize.run({"text": "Onyx Plastics, Inc."}, ctx).value, "Onyx Plastics")
        self.assertEqual(normalize.run({"text": "Onyx Plastics, Inc."}, ctx).status, OK)
        self.assertEqual(normalize.run({"text": "  "}, ctx).status, SKIPPED)
        self.assertEqual(normalize.estimate({"text": "x"}, 1000, ctx), 0.0)

    def test_validate_and_registry(self):
        ctx = Context()
        self.assertEqual(normalize.validate({"text": "{{company}}"}, ctx), [])
        self.assertTrue(normalize.validate({}, ctx))
        self.assertTrue(normalize.validate({"text": "{{company}}", "kind": "person"}, ctx))
        self.assertTrue(normalize.validate({"text": "{{company}}", "colour": "red"}, ctx))
        self.assertIn("normalize", registry())


if __name__ == "__main__":
    unittest.main()
