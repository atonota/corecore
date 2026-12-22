"""The shell contract carries the tenant brand in the bootstrap response (G-63, AJA-6421)."""

import json
import re
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
CONTRACT = BACKEND / "contracts" / "platform_core-shell.openapi.yaml"
SNAPSHOT = BACKEND / "apps/platform_core/platform_core/tests/shell_contract_components.json"
BOOTSTRAP = "/api/method/platform_core.api.shell.get_bootstrap"
BRAND_FIELDS = {"logo_url", "primary_color"}


class ShellBrandingContractTests(unittest.TestCase):
    def setUp(self):
        self.contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
        self.schemas = self.contract["components"]["schemas"]

    def test_bootstrap_requires_the_brand(self):
        bootstrap = self.schemas["Bootstrap"]
        self.assertIn("branding", bootstrap["required"])
        self.assertEqual(bootstrap["properties"]["branding"], {"$ref": "#/components/schemas/Branding"})

    def test_brand_has_a_logo_address_and_a_primary_color(self):
        brand = self.schemas["Branding"]
        self.assertEqual(set(brand["required"]), BRAND_FIELDS)
        self.assertEqual(set(brand["properties"]), BRAND_FIELDS)
        self.assertIs(brand["additionalProperties"], False)
        self.assertTrue(brand["description"])
        for name in BRAND_FIELDS:
            field = brand["properties"][name]
            # Null is the default: the tenant has not defined this value.
            self.assertEqual(field["type"], ["string", "null"], name)
            self.assertIsNone(field["default"], name)
            self.assertTrue(field["description"], name)

    def test_brand_patterns_refuse_foreign_addresses_and_unsafe_colors(self):
        properties = self.schemas["Branding"]["properties"]
        logo = re.compile(properties["logo_url"]["pattern"])
        color = re.compile(properties["primary_color"]["pattern"])
        self.assertTrue(logo.search("/files/tenant-logo.png"))
        for address in (
            "https://other-tenant.example.test/files/logo.png",
            "//other-tenant.example.test/files/logo.png",
            "/private/files/logo.png",
            "javascript:alert(1)",
            # The browser decodes these to a parent folder before it resolves the path.
            "/files/%2e%2e/private/x.png",
            "/files/%2E%2E/x.png",
            "/files/%252e%252e/x.png",
            "/files/a%2f..%2fb.png",
        ):
            self.assertFalse(logo.search(address), address)
        self.assertTrue(color.search("#0a7d5a"))
        for unsafe_color in ("#0A7D5A", "#fff", "red", "#0a7d5a;x", "url(x)"):
            self.assertFalse(color.search(unsafe_color), unsafe_color)

    def test_bootstrap_example_carries_the_brand(self):
        response = self.contract["paths"][BOOTSTRAP]["get"]["responses"]["200"]
        brand = response["content"]["application/json"]["example"]["message"]["branding"]
        self.assertEqual(set(brand), BRAND_FIELDS)

    def test_projection_snapshot_carries_the_same_brand_schema(self):
        snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        self.assertEqual(snapshot["Branding"], self.schemas["Branding"])


if __name__ == "__main__":
    unittest.main()
