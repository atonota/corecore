"""The customization contract names every endpoint of `platform_core.api.customization` (G-97)."""

import ast
import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

try:
    import jsonschema
    import yaml
except ImportError:  # The schema tests need the packages of `requirements-openapi-tests.txt`.
    jsonschema = yaml = None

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


@unittest.skipUnless(jsonschema and yaml, "jsonschema and PyYAML are not installed")
class SetFieldPropertySchemaTests(unittest.TestCase):
    """The request schema refuses what the server refuses (`customization._value`)."""

    def setUp(self):
        contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
        operation = contract["paths"]["/platform_core.api.customization.set_field_property"]["post"]
        schema = operation["requestBody"]["content"]["application/json"]["schema"]
        # The schema points to shared parts of the contract.
        whole = {**schema, "components": contract["components"]}
        self.validator = jsonschema.Draft202012Validator(whole)

    def request(self, prop, property_value):
        body = {"doctype": "Employee", "fieldname": "middle_name"}
        return {**body, "property": prop, "property_value": property_value}

    def test_schema_accepts_the_values_the_server_accepts(self):
        cases = [("label", "İkinci ad"), ("hidden", 0), ("hidden", 1), ("hidden", "0"), ("hidden", "1")]
        cases += [("hidden", True), ("hidden", False)]
        for prop, property_value in cases:
            with self.subTest(property=prop, property_value=property_value):
                self.assertTrue(self.validator.is_valid(self.request(prop, property_value)))

    def test_schema_refuses_the_values_the_server_refuses(self):
        cases = [("label", True), ("label", 1), ("label", ""), ("label", "   "), ("label", "\t\n"), ("label", "\x85")]
        cases += [("hidden", "yes"), ("hidden", 2)]
        for prop, property_value in cases:
            with self.subTest(property=prop, property_value=property_value):
                self.assertFalse(self.validator.is_valid(self.request(prop, property_value)))


# Python `str.strip()` removes these characters. U+0085 is one of them.
STRIP_REMOVES = [chr(code) for code in range(sys.maxunicode + 1) if chr(code).isspace()]
# These classes mean other characters in JavaScript than in Python.
SHORTHAND_CLASS = re.compile(r"\\[sSdDwWbB]")


@unittest.skipUnless(yaml, "PyYAML is not installed")
class LabelPatternTests(unittest.TestCase):
    """A label of the characters that `strip()` removes is empty in JavaScript too (AJA-5669)."""

    def setUp(self):
        contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
        operation = contract["paths"]["/platform_core.api.customization.set_field_property"]["post"]
        schema = operation["requestBody"]["content"]["application/json"]["schema"]
        label = schema["oneOf"][0]["properties"]["property_value"]
        self.pattern = label["pattern"]

    def test_pattern_has_no_shorthand_class(self):
        # JavaScript `\S` lets U+0085 through. Python `strip()` removes U+0085.
        self.assertIsNone(SHORTHAND_CLASS.search(self.pattern), self.pattern)

    def test_python_refuses_every_character_strip_removes(self):
        for char in STRIP_REMOVES:
            with self.subTest(code=f"U+{ord(char):04X}"):
                self.assertIsNone(re.search(self.pattern, char * 3))
        for label in ("a", " İkinci ad ", "\ufeff"):
            with self.subTest(label=label):
                self.assertIsNotNone(re.search(self.pattern, label))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_javascript_refuses_every_character_strip_removes(self):
        script = (
            "const [pattern, chars] = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
            "const re = new RegExp(pattern, 'u');"
            "process.stdout.write(JSON.stringify(chars.filter((c) => re.test(c))));"
        )
        payload = json.dumps([self.pattern, STRIP_REMOVES])
        node_run = subprocess.run(["node", "-e", script], input=payload, capture_output=True, text=True, check=True)
        passed = [f"U+{ord(char):04X}" for char in json.loads(node_run.stdout)]
        self.assertEqual(passed, [])


@unittest.skipUnless(jsonschema and yaml, "jsonschema and PyYAML are not installed")
class SetWorkspaceLayoutSchemaTests(unittest.TestCase):
    """The request schema refuses what the server refuses (`workspace_layout._hidden`)."""

    def setUp(self):
        contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
        operation = contract["paths"]["/platform_core.api.customization.set_workspace_layout"]["post"]
        schema = operation["requestBody"]["content"]["application/json"]["schema"]
        self.validator = jsonschema.Draft202012Validator({**schema, "components": contract["components"]})

    def test_schema_accepts_the_hidden_values_the_server_accepts(self):
        for hidden in (0, 1, "0", "1", True, False):
            with self.subTest(hidden=hidden):
                self.assertTrue(self.validator.is_valid({"workspace": "Selling", "hidden": hidden}))

    def test_schema_refuses_the_hidden_values_the_server_refuses(self):
        for hidden in ("yes", "", 2, "2", None):
            with self.subTest(hidden=hidden):
                self.assertFalse(self.validator.is_valid({"workspace": "Selling", "hidden": hidden}))


if __name__ == "__main__":
    unittest.main()
