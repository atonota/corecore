# SPDX-License-Identifier: AGPL-3.0
"""CC-P208 (G-20): a Turkish team's invoice gets VAT.

Press adds tax only to Indian invoices. press_tr extends the "Invoice" class through the
``extend_doctype_class`` hook. The tests build the class the way Frappe 16 does
(``frappe/model/document.py`` ``_get_extended_class``): the hook classes come first, then the
Press class. ``PressInvoice`` below copies the Press v0.154.1 methods that take part
(``press/press/doctype/invoice/invoice.py``: ``validate``, ``calculate_values``,
``finalize_invoice`` and ``apply_taxes_if_applicable``). The VAT rate is read from the
"Press Settings" record. All teams, amounts and names are made up.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p208.py' -v
"""

import ast
import csv
import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from rate_stubs import APP_ROOT, FakeFrappe, Rejected, load

HOOKS = APP_ROOT / "press_tr" / "hooks.py"
SETTINGS = "Press Settings"


def flt(number, precision=None):
	number = float(number or 0)
	return round(number, precision) if precision is not None else number


class PressInvoice:
	"""The Press v0.154.1 invoice steps that decide the tax, with Press's own early returns."""

	def __init__(self, store, **values):
		self._store = store
		self.items = []
		self.applied_credits = 0
		self.gst = 0
		self.status = "Draft"
		self.docstatus = 0
		self.saved = 0
		self.submitted = False
		self.__dict__.update(values)

	def get(self, field, default=None):
		return getattr(self, field, default)

	def validate(self):
		self.calculate_values()

	def save(self):
		self.validate()
		self.saved += 1

	def submit(self):
		self.submitted = True

	def calculate_values(self):
		if self.status == "Paid" and self.docstatus == 1:
			return
		self.calculate_total()
		self.calculate_amount_due()
		self.apply_taxes_if_applicable()

	def finalize_invoice(self):
		if self.type == "Prepaid Credits":
			return
		self.calculate_values()
		self.status = "Unpaid"
		self.save()

	def calculate_total(self):
		self.total = flt(sum(line["amount"] for line in self.items), 2)

	def calculate_amount_due(self):
		self.amount_due = flt(self.total - self.applied_credits, 2)

	def apply_taxes_if_applicable(self):
		self.amount_due_with_tax = self.amount_due
		self.gst = 0

		if self.payment_mode == "Prepaid Credits":
			return

		if self.currency == "INR" and self.type == "Subscription":
			gst_rate = self._store.singles.get((SETTINGS, "gst_percentage"))
			self.gst = flt(self.amount_due * gst_rate, 2)
			self.amount_due_with_tax = flt(self.amount_due + self.gst, 2)


def hooks():
	tree = ast.parse(HOOKS.read_text())
	values = {}
	for node in tree.body:
		if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
			try:
				values[node.targets[0].id] = ast.literal_eval(node.value)
			except ValueError:
				continue
	return values


class InvoiceVatCase(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(self)
		self.fake.records["Team"] = {
			"team-tr-cc-p208": {"country": "Türkiye", "currency": "TRY"},
			"team-us-cc-p208": {"country": "United States", "currency": "USD"},
			"team-us-try-cc-p208": {"country": "United States", "currency": "TRY"},
			"team-old-tr-cc-p208": {"country": "Turkey", "currency": "TRY"},
		}
		self.fake.singles[(SETTINGS, "vat_percentage")] = 20
		self.fake.singles[(SETTINGS, "gst_percentage")] = 0.18
		load(self, self.fake, extra_modules=self.press_modules())
		sys.modules["frappe"].utils.flt = flt
		sys.modules["frappe"].whitelist = lambda **_kwargs: lambda function: function
		# CC-P207: press_tr.iyzico, loaded by the Invoice hook list, declares Frappe error classes.
		sys.modules["frappe"].ValidationError = type("ValidationError", (Exception,), {})
		sys.modules["frappe"].PermissionError = PermissionError
		self.invoice_class = self.extended_invoice()

	def press_modules(self):
		return {
			"babel": SimpleNamespace(),
			"babel.dates": SimpleNamespace(format_date=Mock()),
			"babel.numbers": SimpleNamespace(format_decimal=Mock()),
			"press": SimpleNamespace(),
			"press.press": SimpleNamespace(),
			"press.press.doctype": SimpleNamespace(),
			"press.press.doctype.communication_info": SimpleNamespace(),
			"press.press.doctype.communication_info.communication_info": SimpleNamespace(
				get_communication_info=Mock()
			),
			# CC-P207: the Invoice hook list also loads press_tr.invoice_charge, which imports requests.
			"requests": SimpleNamespace(RequestException=Exception),
		}

	def extended_invoice(self):
		"""Build the Invoice class from the hook list, as Frappe 16 does."""
		paths = hooks()["extend_doctype_class"].get("Invoice", [])
		self.assertTrue(paths, "press_tr does not extend the Invoice class")
		classes = []
		for path in reversed(paths):
			module_name, class_name = path.rsplit(".", 1)
			sys.modules.pop(module_name, None)
			classes.append(getattr(importlib.import_module(module_name), class_name))
		return type("Invoice", (*classes, PressInvoice), {})

	def invoice(self, team, currency, amount="1000.00", **values):
		defaults = {"type": "Subscription", "payment_mode": "Card"}
		return self.invoice_class(
			self.fake,
			name=f"inv-{team}",
			team=team,
			currency=currency,
			items=[{"amount": float(amount)}],
			**{**defaults, **values},
		)


class CcP208Test(InvoiceVatCase):
	def test_cc_p208_a_turkish_team_try_invoice_shows_20_percent_vat(self):
		invoice = self.invoice("team-tr-cc-p208", "TRY", "1234.50")
		invoice.finalize_invoice()
		self.assertEqual(invoice.status, "Unpaid")
		self.assertEqual(invoice.vat_rate, 20)
		self.assertEqual(invoice.vat_amount, 246.9)
		# Credit pays the total with VAT, so Press's own field carries the whole debt too.
		self.assertEqual(invoice.amount_due, invoice.amount_due_with_tax)
		self.assertEqual(invoice.amount_due_with_tax, 1481.4)
		self.assertEqual(invoice.gst, 0)

	def test_cc_p208_b_team_outside_the_vat_markets_has_no_vat(self):
		# CC-P335 gave Germany its own VAT rule, so a country without a VAT rule is used here.
		# The draft has no VAT. The final invoice stops, because no rule covers the country.
		for team, currency in (("team-us-cc-p208", "USD"), ("team-us-try-cc-p208", "TRY")):
			with self.subTest(team=team):
				invoice = self.invoice(team, currency)
				invoice.save()
				with self.assertRaisesRegex(Rejected, "no tax rate"):
					invoice.finalize_invoice()
				self.assertEqual(invoice.status, "Draft")
				self.assertEqual(invoice.vat_amount, 0)
				self.assertEqual(invoice.vat_rate, 0)
				self.assertEqual(invoice.amount_due_with_tax, 1000.0)

	def test_cc_p208_c_credit_top_up_invoice_keeps_press_tax(self):
		invoice = self.invoice("team-tr-cc-p208", "TRY", type="Prepaid Credits")
		invoice.finalize_invoice()
		self.assertFalse(hasattr(invoice, "amount_due_with_tax"), "finalize must return early")
		invoice.validate()
		self.assertEqual(invoice.vat_amount, 0)
		self.assertEqual(invoice.vat_rate, 0)
		self.assertEqual((invoice.amount_due_with_tax, invoice.gst), (1000.0, 0))

	def test_payment_from_the_credit_balance_keeps_the_vat(self):
		# The credit is an advance without VAT, so the service invoice carries the VAT.
		invoice = self.invoice("team-tr-cc-p208", "TRY", payment_mode="Prepaid Credits")
		invoice.finalize_invoice()
		self.assertEqual((invoice.vat_amount, invoice.amount_due_with_tax), (200.0, 1200.0))

	def test_previous_country_name_counts_as_turkey(self):
		invoice = self.invoice("team-old-tr-cc-p208", "TRY")
		invoice.validate()
		self.assertEqual(invoice.vat_amount, 200.0)

	def test_rate_comes_from_press_settings(self):
		self.fake.singles[(SETTINGS, "vat_percentage")] = 18
		invoice = self.invoice("team-tr-cc-p208", "TRY")
		invoice.validate()
		self.assertEqual((invoice.vat_rate, invoice.vat_amount), (18, 180.0))

	def test_missing_rate_stops_the_turkish_invoice(self):
		self.fake.singles.pop((SETTINGS, "vat_percentage"))
		with self.assertRaises(Rejected):
			self.invoice("team-tr-cc-p208", "TRY").validate()

	def test_indian_invoice_keeps_press_gst(self):
		self.fake.records["Team"]["team-in-cc-p208"] = {"country": "India", "currency": "INR"}
		invoice = self.invoice("team-in-cc-p208", "INR")
		invoice.validate()
		self.assertEqual((invoice.gst, invoice.vat_amount, invoice.amount_due_with_tax), (180.0, 0, 1180.0))


class VatSchemaTest(unittest.TestCase):
	def setUp(self):
		self.fields = Mock()
		modules = {
			"frappe": SimpleNamespace(),
			"frappe.custom": SimpleNamespace(),
			"frappe.custom.doctype": SimpleNamespace(),
			"frappe.custom.doctype.custom_field": SimpleNamespace(),
			"frappe.custom.doctype.custom_field.custom_field": SimpleNamespace(
				create_custom_fields=self.fields
			),
		}
		(self.schema,) = load(self, FakeFrappe(self), "press_tr.invoice_schema", extra_modules=modules)

	def test_vat_fields_are_installed_with_the_vat_label(self):
		self.schema.sync_invoice_fields()
		fields = self.fields.call_args.args[0]
		invoice = {field["fieldname"]: field for field in fields["Invoice"]}
		self.assertEqual(invoice["vat_amount"]["label"], "VAT")
		self.assertTrue(invoice["vat_amount"]["read_only"])
		self.assertTrue(invoice["vat_rate"]["read_only"])
		settings = {field["fieldname"]: field for field in fields[SETTINGS]}
		self.assertEqual(settings["vat_percentage"]["fieldtype"], "Percent")
		for field in (invoice["vat_rate"], invoice["vat_amount"], *fields[SETTINGS]):
			with self.subTest(field=field["fieldname"]):
				self.assertTrue(field.get("description"))

	def test_vat_label_has_turkish_translation(self):
		path = APP_ROOT / "press_tr" / "translations" / "tr.csv"
		with path.open(encoding="utf-8", newline="") as source:
			rows = {(row[0], row[2]): row[1] for row in csv.reader(source)}
		self.assertEqual(rows[("VAT", "Invoice")], "KDV")


if __name__ == "__main__":
	unittest.main()
