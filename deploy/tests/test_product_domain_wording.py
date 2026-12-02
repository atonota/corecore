"""The product domain is described the way the owner decided (AJA-5907, parent AJA-5904).

Decision of 30 November 2026: `corecore.dev` is the address of the product and of the
technical web site. `corecore.app` is the customer-facing promotion site.

These tests run with the standard library only:

    python3 -I -m unittest discover -s deploy/tests
"""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
DRAFT = ROOT / "docs" / "dagitim" / "dns-taslagi.md"
ENVIRONMENTS = ROOT / "docs" / "dagitim" / "ortamlar.md"
PRODUCT_DOMAIN = "`corecore.dev`"
PROMOTION = "tanıtım"
TECHNICAL_SITE = "teknik web sitesinin adresi"


def lines_naming(path, needle):
    return [line for line in path.read_text(encoding="utf-8").splitlines() if needle in line]


class ProductDomainWordingTests(unittest.TestCase):
    def test_readme_calls_the_product_domain_the_technical_site(self):
        matches = lines_naming(README, PRODUCT_DOMAIN)
        self.assertTrue(matches, "README.md does not name the product domain")
        for line in matches:
            self.assertNotIn(PROMOTION, line.lower(), line)
        self.assertTrue(any(TECHNICAL_SITE in line for line in matches), matches)

    def test_readme_names_the_customer_facing_promotion_site(self):
        matches = lines_naming(README, "`corecore.app`")
        self.assertTrue(any("müşteriye dönük tanıtım sitesi" in line.lower() for line in matches), matches)

    def test_dns_draft_note_calls_the_product_domain_the_technical_site(self):
        rows = lines_naming(DRAFT, f"| {PRODUCT_DOMAIN} |")
        self.assertEqual(len(rows), 1, rows)
        note = rows[0].strip().strip("|").split("|")[-1]
        self.assertNotIn(PROMOTION, note.lower(), note)
        self.assertIn(TECHNICAL_SITE, note)

    def test_dns_draft_record_is_unchanged(self):
        self.assertIn("| A | `corecore.dev` | DevOps sorumlusu belirler | prod |", DRAFT.read_text(encoding="utf-8"))

    def test_environment_guide_does_not_call_the_base_name_a_promotion_page(self):
        matches = lines_naming(ENVIRONMENTS, "Prod temel adı `<BRAND_DOMAIN>`")
        self.assertEqual(len(matches), 1, matches)
        self.assertNotIn(PROMOTION, matches[0].lower(), matches[0])
        self.assertIn(TECHNICAL_SITE, matches[0])


if __name__ == "__main__":
    unittest.main()
