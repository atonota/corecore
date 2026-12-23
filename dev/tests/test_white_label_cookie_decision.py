# SPDX-License-Identifier: MIT
"""Check the white label cookie decision (AJA-5416) against the edge configuration.

The white label finding B3 has four points: response headers, the framework's info cookies, the
error answer of a guest and the cookie names of the identity server. Decision 0030 records what
was done for each point and why the identity server keeps its cookie names. The edge must then
leave cookies alone: a rule that renames them would break the sign-in pages, which read two of
them in the browser.

The repository is public, so the decision must not name the software behind the product. The
test uses the hashed list of the name guard for that check.

Run: python3 -B -m unittest discover -s dev/tests -p test_white_label_cookie_decision.py -v
"""

import importlib.util
import re
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
DECISION = BACKEND / "docs/decisions/0030-white-label-cookies.md"
CADDYFILE = BACKEND / "deploy/compose/Caddyfile"
NAME_GUARD = BACKEND / "dev/name_guard/check_pr_text.py"

# The four points of the finding, in the order of its acceptance criteria.
SECTIONS = (
    "1. Yanıt başlıkları",
    "2. Bilgi çerezleri",
    "3. Giriş yapmamış kişinin hata yanıtı",
    "4. Kimlik sunucusunun çerez adları",
)


def section(document: str, title: str) -> str:
    marker = f"## {title}\n"
    return document.split(marker, 1)[1].split("\n## ", 1)[0] if marker in document else ""


def name_guard():
    spec = importlib.util.spec_from_file_location("check_pr_text", NAME_GUARD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WhiteLabelCookieDecisionTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(DECISION.is_file(), "decision 0030 is missing")
        self.decision = DECISION.read_text(encoding="utf-8")

    def test_decision_answers_every_point_of_the_finding(self):
        for title in SECTIONS:
            with self.subTest(section=title):
                self.assertTrue(section(self.decision, title).strip(), f"section {title!r} is missing or empty")

    def test_each_point_names_its_proof(self):
        # Points 1 to 3 point to the pull request that did the work. Point 4 states the remaining risk.
        for title, proof in zip(SECTIONS, ("#285", "#287", "#288", "Kalan risk")):
            with self.subTest(section=title):
                self.assertIn(proof, section(self.decision, title))

    def test_decision_names_no_listed_software(self):
        guard = name_guard()
        found = guard.scan_text(self.decision, guard.load_families(guard.HASHES))
        self.assertEqual(found, [], "the decision names software from the name guard list")

    def test_edge_leaves_cookies_alone(self):
        # Point 4: the identity server keeps its cookie names, so the edge must not rewrite them.
        caddyfile = CADDYFILE.read_text(encoding="utf-8")
        self.assertNotRegex(caddyfile, r"(?im)^\s*-?set-cookie\b", "the edge has a rule for Set-Cookie")
        self.assertNotRegex(caddyfile, r"(?im)^\s*(request_header\s+)?-?cookie\b", "the edge has a rule for Cookie")
        self.assertNotRegex(caddyfile, r"(?m)^\s*request_header\b", "the edge changes request headers")
        self.assertIsNotNone(re.search(r"(?m)^\(security_headers\) \{$", caddyfile), "security_headers snippet missing")


if __name__ == "__main__":
    unittest.main()
