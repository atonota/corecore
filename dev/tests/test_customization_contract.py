"""The customization contract names every endpoint of `platform_core.api.customization` (G-97)."""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "apps" / "platform_core" / "platform_core" / "api" / "customization.py"
CONTRACT = ROOT / "contracts" / "platform_core-customization.openapi.yaml"
# AJA-2633: the three endpoints of the shared workspaces.
WORKSPACE_ENDPOINTS = ("list_workspaces", "set_workspace_layout", "reset_workspace_layout")


def endpoints() -> list[str]:
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    return [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]


class CustomizationContractTests(unittest.TestCase):
    def test_module_has_the_workspace_endpoints(self):
        for endpoint in WORKSPACE_ENDPOINTS:
            self.assertIn(endpoint, endpoints())

    def test_contract_names_every_endpoint(self):
        text = CONTRACT.read_text(encoding="utf-8")
        for endpoint in endpoints():
            with self.subTest(endpoint=endpoint):
                self.assertIn(f"\n  /platform_core.api.customization.{endpoint}:\n", text)


if __name__ == "__main__":
    unittest.main()
