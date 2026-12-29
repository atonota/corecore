# SPDX-License-Identifier: AGPL-3.0
"""Every custom field that the invoice code reads is created on the right DocType."""

import sys
import unittest
from pathlib import Path
from types import ModuleType

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rate_stubs import FakeFrappe, load

CUSTOM_FIELD = "frappe.custom.doctype.custom_field.custom_field"


class InvoiceSchemaTest(unittest.TestCase):
	def setUp(self):
		created = {}
		parts = CUSTOM_FIELD.split(".")
		modules = {
			".".join(parts[:end]): ModuleType(".".join(parts[:end])) for end in range(2, len(parts) + 1)
		}
		modules[CUSTOM_FIELD].create_custom_fields = created.update
		(schema,) = load(self, FakeFrappe(self), "press_tr.invoice_schema", extra_modules=modules)
		schema.sync_invoice_fields()
		self.fields = {doctype: [field["fieldname"] for field in rows] for doctype, rows in created.items()}

	def test_team_keeps_its_vat_number_and_its_budget_alert(self):
		self.assertEqual(
			self.fields["Team"],
			["ptr_vat_number", "ptr_vat_number_valid", "budget_alert_threshold_try"],
		)

	def test_sales_tax_is_stored_on_the_invoice(self):
		for fieldname in (
			"vat_rate",
			"vat_amount",
			"sales_tax_amount",
			"sales_tax_lines",
			"sales_tax_source",
		):
			with self.subTest(field=fieldname):
				self.assertIn(fieldname, self.fields["Invoice"])
				self.assertNotIn(fieldname, self.fields["Team"])


if __name__ == "__main__":
	unittest.main()
