# SPDX-License-Identifier: MIT
"""AI-06: the gate links every function to the AI inventory with owner, input, output and purpose."""

import io
import json
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import gate

APP = "apps/inventory_app/inventory_app"
SOURCE_MARKER = "SENTINEL-SOURCE-TEXT-06b1"


class AiInventoryTests(unittest.TestCase):
    def setUp(self):
        # The fixture lives outside any repository, so Git based checks see no tracked files.
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.write(f"{APP}/__init__.py", "")
        self.write(
            f"{APP}/hooks.py",
            'app_name = "inventory_app"\nai_tools = ["inventory_app.tools.declare"]\n',
        )
        self.write(
            f"{APP}/tools.py",
            f'''
            from typing import Literal

            from pydantic import BaseModel


            class LookupArguments(BaseModel):
                """Arguments of the lookup tool."""

                name: str


            async def lookup(name: str, *, limit: int = 5) -> dict[str, int]:
                """Look up one card. {SOURCE_MARKER}"""

                def _score(item: "Card") -> float:
                    return 1.0

                return {{}}


            def _hidden(token: str = "{SOURCE_MARKER}") -> None:
                pass


            class Store:
                """Store cards."""

                async def _load(self, key: Literal["{SOURCE_MARKER}"], *rest, **options) -> bytes:
                    return b""


            def declare():
                """Declare the tools of this app."""
                return [
                    {{
                        "name": "lookup",
                        "description": "Look up one card.",
                        "kind": "read",
                        "arguments": "inventory_app.tools.LookupArguments",
                        "handler": "inventory_app.tools.lookup",
                    }}
                ]
            ''',
        )
        self.write(f"{APP}/tests/test_tools.py", "def test_nothing():\n    pass\n")

    def write(self, path, content):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(textwrap.dedent(content).lstrip("\n"), encoding="utf-8")

    def inventory(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = ["ai-readiness", "--root", str(self.root), "--json"]
        with patch("sys.argv", argv), redirect_stdout(stdout), redirect_stderr(stderr):
            code = gate.main()
        self.assertIn(code, (0, 1), stderr.getvalue())
        self.assertNotIn(SOURCE_MARKER, stdout.getvalue() + stderr.getvalue())
        return {entry["name"]: entry for entry in json.loads(stdout.getvalue())["inventory"]}

    def test_private_nested_and_async_functions_record_owner_input_output_and_purpose(self):
        inventory = self.inventory()

        self.assertEqual(
            inventory["inventory_app.tools.lookup.<locals>._score"],
            {
                "name": "inventory_app.tools.lookup.<locals>._score",
                "owner": {
                    "app": "inventory_app",
                    "module": "inventory_app.tools",
                    "scope": "inventory_app.tools.lookup",
                },
                "async": False,
                "inputs": [{"name": "item", "kind": "positional", "annotation": "Card"}],
                "output": "float",
                "purpose": "none",
                "tool": False,
            },
        )
        self.assertEqual(
            inventory["inventory_app.tools.Store._load"],
            {
                "name": "inventory_app.tools.Store._load",
                "owner": {
                    "app": "inventory_app",
                    "module": "inventory_app.tools",
                    "scope": "inventory_app.tools.Store",
                },
                "async": True,
                "inputs": [
                    {"name": "self", "kind": "positional", "annotation": None},
                    {"name": "key", "kind": "positional", "annotation": "Literal[str]"},
                    {"name": "rest", "kind": "var_positional", "annotation": None},
                    {"name": "options", "kind": "var_keyword", "annotation": None},
                ],
                "output": "bytes",
                "purpose": "none",
                "tool": False,
            },
        )
        self.assertEqual(
            inventory["inventory_app.tools.lookup"],
            {
                "name": "inventory_app.tools.lookup",
                "owner": {
                    "app": "inventory_app",
                    "module": "inventory_app.tools",
                    "scope": "inventory_app.tools",
                },
                "async": True,
                "inputs": [
                    {"name": "name", "kind": "positional", "annotation": "str"},
                    {"name": "limit", "kind": "keyword_only", "annotation": "int"},
                ],
                "output": "dict[str, int]",
                "purpose": "tool_handler",
                "tool": True,
            },
        )
        self.assertEqual(inventory["inventory_app.tools._hidden"]["output"], "None")
        self.assertNotIn("inventory_app.tests.test_tools.test_nothing", inventory)

    def test_inventory_does_not_turn_a_closed_function_into_a_tool(self):
        inventory = self.inventory()

        tools = sorted(name for name, entry in inventory.items() if entry["tool"])
        self.assertEqual(tools, ["inventory_app.tools.lookup"])
        self.assertEqual(inventory["inventory_app.tools.declare"]["purpose"], "tool_registration")
        for closed in (
            "inventory_app.tools._hidden",
            "inventory_app.tools.Store._load",
            "inventory_app.tools.lookup.<locals>._score",
        ):
            self.assertEqual(inventory[closed]["purpose"], "none", closed)
            self.assertFalse(inventory[closed]["tool"], closed)


if __name__ == "__main__":
    unittest.main()
