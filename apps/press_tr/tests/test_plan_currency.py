"""G-10: the seeded plan list, the invoice rate fields and the lira pricing hooks.

``press_tr.plans`` still keeps the seeded plan list in US dollars. PR #53 (AJA-136) later made the
Turkish lira the first currency: a Site Plan stores ``price_try`` and Press reads the daily price
from it. A new team from Türkiye opens in TRY (AJA-6872). Press's own price checks read
``price_usd``, so every lira plan keeps a dollar equivalent: above zero on a paid plan, zero on a
free plan. ``dev/press/test_price_revision.py`` tests these pricing functions.

The test needs no Frappe install: ``frappe`` is replaced with an in-memory stub.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from rate_stubs import FakeFrappe, load


class PlanCurrencyTest(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(self)
		(self.plans,) = load(self, self.fake, "press_tr.plans")

	def test_prices_are_us_dollars_from_one_place(self):
		self.assertEqual(self.plans.CURRENCY, "USD")
		prices = {plan["name"]: plan["price_usd"] for plan in self.plans.PLANS}
		self.assertEqual(
			prices,
			{
				"press-tr-starter": 400,
				"press-tr-growth": 750,
				"press-tr-enterprise": None,
				"press-tr-trial": 0,
			},
		)

	def test_migrate_writes_dollar_prices(self):
		self.plans.sync_plans()
		rows = self.fake.records["Site Plan"]
		self.assertEqual(rows["press-tr-starter"]["price_usd"], 400)
		self.assertEqual(rows["press-tr-growth"]["price_usd"], 750)
		# Press needs a number. The Enterprise plan is never listed to customers.
		self.assertEqual(rows["press-tr-enterprise"]["price_usd"], 0)
		self.assertEqual(rows["press-tr-trial"]["price_usd"], 0)
		self.assertTrue(all(row["price_inr"] == 0 for row in rows.values()))
		self.assertTrue(all("price_try" not in row for row in rows.values()))

	def test_paid_plans_have_a_price_above_zero_and_free_plans_have_zero(self):
		for plan in self.plans.PLANS:
			with self.subTest(plan=plan["name"]):
				if plan["trial"]:
					self.assertEqual(plan["price_usd"], 0)
				elif plan["self_service"]:
					self.assertGreater(plan["price_usd"], 0)
				else:
					self.assertIsNone(plan["price_usd"])

	def test_panel_plan_list_shows_dollars_and_a_contact_message(self):
		plans = {plan["name"]: plan for plan in self.plans.public_plans()}
		self.assertEqual(list(plans), [plan["name"] for plan in self.plans.PLANS])
		self.assertTrue(all(plan["currency"] == "USD" for plan in plans.values()))
		self.assertEqual(plans["press-tr-starter"]["price_usd"], 400)
		self.assertFalse(plans["press-tr-starter"]["contact_us"])
		enterprise = plans["press-tr-enterprise"]
		self.assertIsNone(enterprise["price_usd"])
		self.assertTrue(enterprise["contact_us"])
		self.assertFalse(enterprise["self_service"])
		self.assertEqual(plans["press-tr-trial"]["trial_days"], 14)
		self.assertIsNone(plans["press-tr-growth"]["trial_days"])


class InvoiceSchemaTest(unittest.TestCase):
	def setUp(self):
		self.fields = Mock()
		extra = {
			"frappe.custom": SimpleNamespace(),
			"frappe.custom.doctype": SimpleNamespace(),
			"frappe.custom.doctype.custom_field": SimpleNamespace(),
			"frappe.custom.doctype.custom_field.custom_field": SimpleNamespace(
				create_custom_fields=self.fields
			),
		}
		(self.schema,) = load(self, FakeFrappe(self), "press_tr.invoice_schema", extra_modules=extra)

	def test_fields_live_on_the_documents_press_serializes(self):
		self.schema.sync_billing_fields()
		installed = self.fields.call_args.args[0]
		for doctype, fields in (
			("Team", {"is_efatura_taxpayer": "Check", "kep_address": "Data"}),
			("Address", {"tax_id": "Data", "tax_office": "Data"}),
		):
			self.assertEqual({f["fieldname"]: f["fieldtype"] for f in installed[doctype]}, fields)

	def test_invoice_keeps_its_rate_in_read_only_fields(self):
		self.schema.sync_invoice_fields()
		fields = self.fields.call_args.args[0]
		# CC-P208 adds the VAT fields of the invoice and the VAT rate of Press Settings.
		# CC-P217 adds the Turkish lira team limit fields of Press Settings and Team.
		# CC-P335 adds the VAT number fields of the team.
		self.assertEqual(list(fields), ["Invoice", "Team", "Press Settings"])
		names = [field["fieldname"] for field in fields["Invoice"]]
		self.assertEqual(
			names,
			[
				"gib_state",
				"gib_number",
				"gib_ettn",
				"gib_response",
				"gib_xml",
				"try_exchange_rate",
				"try_exchange_rate_date",
				"try_exchange_rate_source",
				"try_total",
				"ecb_rate",
				"ecb_rate_date",
				"ecb_rate_source",
				"ecb_first_invoice",
				# CC-P212: the e-invoice result of the invoice.
				"e_invoice_type",
				"ettn",
				"gib_status",
				"e_invoice_pdf",
				"e_invoice_xml",
				"vat_rate",
				"vat_amount",
				# The taxed amount, the gift credit discount and the lira amounts of the VAT.
				"vat_base",
				"gift_discount",
				"vat_base_try",
				"vat_amount_try",
				"vat_country",
				"vat_reverse_charge",
				"vat_note",
				# CC-P336: the sales tax lines and their source.
				"sales_tax_amount",
				"sales_tax_lines",
				"sales_tax_source",
			],
		)
		for field in fields["Invoice"]:
			with self.subTest(field=field["fieldname"]):
				self.assertEqual((field["read_only"], field["no_copy"]), (1, 1))

	def test_no_turkish_lira_field_is_created_on_site_plan(self):
		self.schema.sync_invoice_fields()
		self.assertNotIn("Site Plan", self.fields.call_args.args[0])


class LiraPricingHooksTest(unittest.TestCase):
	def setUp(self):
		(self.hooks,) = load(self, FakeFrappe(self), "press_tr.hooks")

	def test_hooks_use_lira_pricing_with_a_dollar_equivalent(self):
		self.assertIn("press_tr.pricing.SitePlanPricing", self.hooks.extend_doctype_class["Site Plan"])
		self.assertEqual(
			self.hooks.override_whitelisted_methods["press.api.site.get_site_plans"],
			"press_tr.pricing.get_panel_plans",
		)
		self.assertIn(
			"press_tr.pricing.require_usd_equivalent", self.hooks.doc_events["Site Plan"]["validate"]
		)
		# The currency is set first. CC-P217 then sets the lira spending limit.
		self.assertEqual(
			self.hooks.doc_events["Team"]["before_insert"],
			["press_tr.pricing.set_team_currency", "press_tr.team_limits.set_new_team_limits"],
		)

	def test_billing_fields_are_created_on_install_and_migrate(self):
		entry = "press_tr.invoice_schema.sync_billing_fields"
		self.assertEqual(self.hooks.after_install.count(entry), 1)
		self.assertEqual(self.hooks.after_migrate.count(entry), 1)

	def test_invoice_fields_are_created_on_install_and_migrate(self):
		entry = "press_tr.invoice_schema.sync_invoice_fields"
		self.assertEqual(self.hooks.after_install.count(entry), 1)
		self.assertEqual(self.hooks.after_migrate.count(entry), 1)


if __name__ == "__main__":
	unittest.main()
