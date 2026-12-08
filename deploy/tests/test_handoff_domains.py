"""Two handoff documents must not send people to the old addresses (AJA-4473).

The project owner chose new domains on 30 November 2026 (AJA-4446):
the application lives on BRAND_DOMAIN, the sign-in page on login.IDENTITY_DOMAIN
and the API gateway on api.IDENTITY_DOMAIN. brand.env holds both values.

docs/handoff/ is outside the brand scan (brand-exclusions.txt), so the brand
test does not see these two documents. This test reads them directly.

A document passes in one of two ways:
1. It names neither the old domain nor an "api.login." identity host.
2. Its preamble (the text before the first "## " heading) holds the
   invalid-document warning line that INVALID_WARNING matches.

The old domain is built from parts so this file never writes it out.
"""

import importlib.util
import re
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("brand", BACKEND / "deploy" / "brand.py")
brand_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(brand_module)

BRAND = brand_module.load_brand()
HANDOFF_DOCS = (
    "docs/handoff/canli-deneme-listesi.md",
    "docs/handoff/atonota-login-platforms.md",
)
OLD_DOMAIN = re.compile(r"atonota[.]net", re.IGNORECASE)
OLD_IDENTITY_HOST = re.compile(r"(?<![\w.-])api[.]login[.]", re.IGNORECASE)
INVALID_WARNING = re.compile(r"^>\s*\*\*Bu belge geçersiz\.\*\*", re.MULTILINE)


def preamble(text):
    """The text before the first second-level heading."""
    match = re.search(r"^## ", text, re.MULTILINE)
    return text if match is None else text[: match.start()]


def is_marked_invalid(text):
    return INVALID_WARNING.search(preamble(text)) is not None


def stale_lines(text):
    """Return 'line: text' for every line that names an old address."""
    if is_marked_invalid(text):
        return []
    hits = []
    for number, line in enumerate(text.splitlines(), 1):
        if OLD_DOMAIN.search(line) or OLD_IDENTITY_HOST.search(line):
            hits.append(f"{number}: {line.strip()}")
    return hits


OLD = "atonota" + ".net"


class StaleLinesTests(unittest.TestCase):
    """The checker on small sample texts."""

    def test_old_domain_is_caught(self):
        self.assertEqual(stale_lines(f"# Başlık\n\nAdres `panel.{OLD}` olur.\n"), [f"3: Adres `panel.{OLD}` olur."])

    def test_old_identity_host_form_is_caught(self):
        text = "# Başlık\n\nGiriş `https://api.login.<ortam tabanı>/realms` olur.\n"
        self.assertEqual(len(stale_lines(text)), 1)

    def test_new_addresses_pass(self):
        identity, brand = BRAND["IDENTITY_DOMAIN"], BRAND["BRAND_DOMAIN"]
        text = f"# Başlık\n\nGiriş `login.{identity}`. Geçit `api.{identity}`. Uygulama `{brand}`.\n"
        self.assertEqual(stale_lines(text), [])

    def test_warning_in_preamble_is_accepted(self):
        text = f"# Başlık\n\n> **Bu belge geçersiz.** Doğru belge başka yerde.\n\n## Bölüm\n\n`api.login.{OLD}`\n"
        self.assertTrue(is_marked_invalid(text))
        self.assertEqual(stale_lines(text), [])

    def test_warning_after_first_section_is_not_accepted(self):
        text = f"# Başlık\n\n## Bölüm\n\n> **Bu belge geçersiz.**\n\n`{OLD}`\n"
        self.assertFalse(is_marked_invalid(text))
        self.assertEqual(len(stale_lines(text)), 1)

    def test_word_alone_is_not_a_warning(self):
        text = f"# Başlık\n\nBu adres geçersiz olabilir: `{OLD}`.\n"
        self.assertFalse(is_marked_invalid(text))


class HandoffDocumentTests(unittest.TestCase):
    """The real documents in the repository."""

    def test_handoff_docs_have_no_stale_addresses(self):
        for rel in HANDOFF_DOCS:
            with self.subTest(document=rel):
                text = (BACKEND / rel).read_text(encoding="utf-8")
                self.assertEqual(stale_lines(text), [], f"{rel} eski adres taşıyor")


if __name__ == "__main__":
    unittest.main()
