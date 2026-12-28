# SPDX-License-Identifier: MIT
"""The “Identity” section contract names exactly the operations and parameters of the site code."""

import ast
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "contracts/platform_core-identity-console.openapi.json"
IDENTITY = ROOT / "apps/platform_core/platform_core/identity"
PREFIX = "/platform_core.api.identity_console."


def operations():
    tree = ast.parse((IDENTITY / "console.py").read_text(encoding="utf-8"))
    return next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and getattr(node.targets[0], "id", "") == "OPERATIONS"
    )


def parameters(operation):
    if "requestBody" in operation:
        return set(
            operation["requestBody"]["content"]["application/json"]["schema"][
                "properties"
            ]
        )
    return {parameter["name"] for parameter in operation.get("parameters", [])}


class IdentityConsoleContractTest(unittest.TestCase):
    def setUp(self):
        self.paths = json.loads(CONTRACT.read_text(encoding="utf-8"))["paths"]

    def test_operations_methods_and_parameters_match_the_code(self):
        self.assertEqual(
            {
                path.removeprefix(PREFIX): {
                    method: parameters(operation) for method, operation in methods.items()
                }
                for path, methods in self.paths.items()
            },
            {
                name: {method.lower(): set(names)}
                for name, (method, _path, names) in operations().items()
            },
        )

    def test_the_contract_names_every_error_type_of_the_section(self):
        contract = CONTRACT.read_text(encoding="utf-8")
        tree = ast.parse((IDENTITY / "exceptions.py").read_text(encoding="utf-8"))
        names = {
            node.name
            for node in tree.body
            if isinstance(node, ast.ClassDef)
            and node.name.startswith("IdentityConsole")
        }
        self.assertTrue(names)
        for name in names | {"ReauthenticationRequired"}:
            self.assertIn(f'"{name}"', contract)

    def test_every_operation_is_open_to_a_panel_account(self):
        hooks = (IDENTITY.parent / "hooks.py").read_text(encoding="utf-8")
        for name in operations():
            self.assertIn(f'"platform_core.api.identity_console.{name}"', hooks)


if __name__ == "__main__":
    unittest.main()
