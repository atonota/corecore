# SPDX-License-Identifier: MIT
"""Every custom field that the invoice code reads is created on the right DocType."""

import ast
import importlib
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "press_tr"
SOURCE = APP / "invoice_schema.py"


class InvoiceSchemaTest(unittest.TestCase):
	def created_fields(self):
		created = {}
		name = "frappe.custom.doctype.custom_field.custom_field"
		parts = name.split(".")
		modules = {
			".".join(parts[:end]): ModuleType(".".join(parts[:end])) for end in range(1, len(parts) + 1)
		}
		modules[name].create_custom_fields = created.update
		with patch.dict(sys.modules, modules):
			sys.modules.pop("press_tr.invoice_schema", None)
			importlib.import_module("press_tr.invoice_schema").sync_invoice_fields()
			sys.modules.pop("press_tr.invoice_schema", None)
		return {doctype: [field["fieldname"] for field in fields] for doctype, fields in created.items()}

	def test_no_field_list_replaces_another_list_of_the_same_doctype(self):
		for node in ast.walk(ast.parse(SOURCE.read_text(encoding="utf-8"))):
			if isinstance(node, ast.Dict):
				keys = [key.value for key in node.keys if isinstance(key, ast.Constant)]
				self.assertEqual(len(keys), len(set(keys)), f"line {node.lineno}: {keys}")

	def test_team_keeps_its_vat_number_and_its_budget_alert(self):
		self.assertEqual(
			self.created_fields()["Team"],
			["ptr_vat_number", "ptr_vat_number_valid", "budget_alert_threshold_try"],
		)

	def test_sales_tax_is_stored_on_the_invoice(self):
		fields = self.created_fields()
		for fieldname in (
			"vat_rate",
			"vat_amount",
			"sales_tax_amount",
			"sales_tax_lines",
			"sales_tax_source",
		):
			with self.subTest(field=fieldname):
				self.assertIn(fieldname, fields["Invoice"])
				self.assertNotIn(fieldname, fields["Team"])

	def test_no_doctype_lists_a_field_twice(self):
		for path in sorted(APP.glob("**/doctype/*/*.json")):
			with self.subTest(doctype=path.stem):
				schema = json.loads(path.read_text(encoding="utf-8"))
				names = [field["fieldname"] for field in schema.get("fields", [])]
				self.assertEqual(sorted(set(names)), sorted(names))
				self.assertEqual(len(set(schema.get("field_order", []))), len(schema.get("field_order", [])))


if __name__ == "__main__":
	unittest.main()
