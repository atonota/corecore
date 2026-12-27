# SPDX-License-Identifier: MIT
"""A module or class must not define the same function or class name twice.

The second definition silently replaces the first one. Two branches can each add the name in a
different place, so Git reports no conflict and every caller of the first definition breaks.
"""

import ast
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
        names = Counter(node.name for node in body if isinstance(node, DEFINITIONS) and not node.decorator_list)
        found += [prefix + name for name, count in names.items() if count > 1]
    return found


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


if __name__ == "__main__":
    unittest.main()
