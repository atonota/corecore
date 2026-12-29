# SPDX-License-Identifier: MIT
"""A module or class must not define the same function or class name twice.

The second definition silently replaces the first one. Two branches can each add the name in a
different place, so Git reports no conflict and every caller of the first definition breaks.
The same holds for a key written twice in a dict literal and for a field listed twice in a DocType.
"""

import ast
import json
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FOLDERS = ("apps", "contracts", "deploy", "dev", "identity")
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def duplicate_definitions(source: str) -> list[str]:
    """Names defined more than once in one body. Decorated names (property, overload) are left out."""
    tree = ast.parse(source)
    bodies = [("", tree.body)]
    bodies += [(f"{node.name}.", node.body) for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    found = []
    for prefix, body in bodies:
        names = Counter(
            node.name for node in body if isinstance(node, DEFINITIONS) and not node.decorator_list
        )
        found += [prefix + name for name, count in names.items() if count > 1]
    return found


def duplicate_keys(source: str) -> list[str]:
    """Constant keys written more than once in one dict literal. Python keeps only the last value."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Dict):
            keys = Counter(repr(key.value) for key in node.keys if isinstance(key, ast.Constant))
            found += [f"line {node.lineno}: {key}" for key, count in keys.items() if count > 1]
    return found


def duplicate_fields(schema: dict) -> list[str]:
    """Field names listed more than once in the fields or the field order of a DocType."""
    names = Counter(field.get("fieldname") for field in schema.get("fields", []))
    order = Counter(schema.get("field_order", []))
    return sorted({name for counts in (names, order) for name, count in counts.items() if count > 1})


class DuplicateDefinitionTest(unittest.TestCase):
    def test_a_second_definition_is_found(self):
        source = "def region(a, b): ...\n\nclass Box:\n    def size(self): ...\n    def size(self): ...\n\ndef region(a): ...\n"
        self.assertEqual(duplicate_definitions(source), ["region", "Box.size"])

    def test_decorated_definitions_are_allowed(self):
        source = "class Box:\n    @property\n    def size(self): ...\n    @size.setter\n    def size(self, value): ...\n"
        self.assertEqual(duplicate_definitions(source), [])

    def test_no_python_file_defines_a_name_twice(self):
        files = [path for folder in FOLDERS for path in (ROOT / folder).rglob("*.py")]
        self.assertGreater(len(files), 500)
        found = {
            str(path.relative_to(ROOT)): names
            for path in files
            if "node_modules" not in path.parts
            and (names := duplicate_definitions(path.read_text(encoding="utf-8")))
        }
        self.assertEqual(found, {})

    def test_a_second_key_and_a_second_field_are_found(self):
        self.assertEqual(duplicate_keys('{"Team": [1], "Invoice": [2], "Team": [3]}'), ["line 1: 'Team'"])
        self.assertEqual(duplicate_keys('[{"Team": 1}, {"Team": 2}]'), [])
        fields = [{"fieldname": "invoice"}, {"fieldname": "plan"}, {"fieldname": "invoice"}]
        self.assertEqual(duplicate_fields({"fields": fields}), ["invoice"])
        self.assertEqual(duplicate_fields({"fields": fields[:2], "field_order": ["plan", "plan"]}), ["plan"])

    def test_no_dict_literal_repeats_a_key(self):
        files = [path for folder in FOLDERS for path in (ROOT / folder).rglob("*.py")]
        found = {
            str(path.relative_to(ROOT)): keys
            for path in files
            if "node_modules" not in path.parts and (keys := duplicate_keys(path.read_text(encoding="utf-8")))
        }
        self.assertEqual(found, {})

    def test_no_doctype_lists_a_field_twice(self):
        files = sorted((ROOT / "apps").rglob("doctype/*/*.json"))
        self.assertGreater(len(files), 20)
        found = {
            str(path.relative_to(ROOT)): names
            for path in files
            if (names := duplicate_fields(json.loads(path.read_text(encoding="utf-8"))))
        }
        self.assertEqual(found, {})


if __name__ == "__main__":
    unittest.main()
