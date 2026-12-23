# SPDX-License-Identifier: MIT
"""Static checks of the paged customer list (G-150, AJA-6867).

Written before the code (D-2). The tests read files only, so they run without Frappe:
`python3 -I -m unittest discover -s apps/platform_core/platform_core/reseller/tests
-t apps/platform_core -p 'test_reseller_paging_contract.py'`

G-150 asks for an explicit field list, server-side paging and an index chosen by the query plan.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = APP_DIR.parents[2]
API_FILE = APP_DIR / "api" / "reseller.py"
RULE_FILE = APP_DIR / "reseller" / "customers.py"
CONTROLLER = APP_DIR / "reseller" / "doctype" / "reseller_customer_link" / "reseller_customer_link.py"
CONTRACT_FILE = BACKEND_DIR / "contracts" / "platform_core-reseller.openapi.yaml"
PATH = "  /platform_core.api.reseller.list_customers:"


def function(path: Path, name: str) -> ast.FunctionDef:
	for node in ast.parse(path.read_text(encoding="utf-8")).body:
		if isinstance(node, ast.FunctionDef) and node.name == name:
			return node
	raise AssertionError(f"{name} is not in {path.name}")


def contract_section() -> str:
	text = CONTRACT_FILE.read_text(encoding="utf-8")
	begin = text.index(PATH)
	end = text.find("\n  /", begin + len(PATH))
	return text[begin : end if end != -1 else len(text)]


class TestPagedCustomerList(unittest.TestCase):
	def test_the_endpoint_takes_start_and_page_length(self):
		for path in (API_FILE, RULE_FILE):
			names = [arg.arg for arg in function(path, "list_customers").args.args]
			self.assertEqual(names, ["start", "page_length"], path.name)

	def test_the_query_has_an_explicit_field_list_and_a_page(self):
		source = ast.unparse(function(RULE_FILE, "list_customers"))
		self.assertIn("fields=", source)
		self.assertIn("limit_start=", source)
		self.assertIn("limit_page_length=", source)

	def test_the_contract_names_the_page_parameters(self):
		section = contract_section()
		for name in ("start", "page_length"):
			self.assertIn(f"- name: {name}\n          in: query", section)
		self.assertIn("maximum: 100", section)
		self.assertIn('"400":', section)

	def test_the_link_table_has_the_index_of_the_list_query(self):
		node = function(CONTROLLER, "on_doctype_update")
		source = ast.unparse(node)
		self.assertIn("add_index", source)
		self.assertIn("['reseller_tenant', 'customer_tenant']", source)


if __name__ == "__main__":
	unittest.main()
