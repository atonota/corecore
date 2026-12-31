"""GILT step 5c: contracts name the translation contexts the code really uses."""

import re
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
IDENTITY_CONTRACT = BACKEND / "contracts" / "platform_core-identity.openapi.yaml"
sys.path.insert(0, str(BACKEND / "apps" / "platform_core"))
from platform_core import translation_catalog  # noqa: E402

IDENTITY_CATALOG = BACKEND / "apps" / "platform_core" / "platform_core" / "locale" / "tr.po"
IDENTITY_SOURCE = BACKEND / "apps" / "platform_core" / "platform_core" / "www" / "login.py"


class IdentityContractContextTests(unittest.TestCase):
    def test_contract_context_matches_code_and_catalog(self):
        contract = IDENTITY_CONTRACT.read_text(encoding="utf-8")
        named = set(re.findall(r"with the context `([^`]+)`", contract))
        self.assertEqual(named, {"platform_core.identity"})
        self.assertIn('context="platform_core.identity"', IDENTITY_SOURCE.read_text(encoding="utf-8"))
        contexts = {context for _source, _text, context in translation_catalog.read_rows(IDENTITY_CATALOG)}
        self.assertIn("platform_core.identity", contexts)


if __name__ == "__main__":
    unittest.main()
