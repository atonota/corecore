"""G-10: prices are stored and shown in US dollars.

Prices are stored in US dollars. The product owner decided on 24 November 2026 that the Turkish
lira price is computed from the daily rate (``test_exchange_rates.py``). No lira price is stored on
a Site Plan. Press's own price checks read ``price_usd``, so a paid plan needs a dollar
price above zero and a free plan keeps zero. Press already gives a team from Türkiye the USD
currency (``Team.before_insert``), so press_tr changes no team currency.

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

	def test_invoice_keeps_its_rate_in_read_only_fields(self):
		self.schema.sync_invoice_fields()
		fields = self.fields.call_args.args[0]
		self.assertEqual(list(fields), ["Invoice"])
		names = [field["fieldname"] for field in fields["Invoice"]]
		self.assertEqual(
			names, ["try_exchange_rate", "try_exchange_rate_date", "try_exchange_rate_source", "try_total"]
		)
		for field in fields["Invoice"]:
			with self.subTest(field=field["fieldname"]):
				self.assertEqual((field["read_only"], field["no_copy"]), (1, 1))

	def test_no_turkish_lira_field_is_created_on_site_plan(self):
		self.schema.sync_invoice_fields()
		self.assertNotIn("Site Plan", self.fields.call_args.args[0])


class NoStoredLiraPriceTest(unittest.TestCase):
	def setUp(self):
		(self.hooks,) = load(self, FakeFrappe(self), "press_tr.hooks")

	def test_hooks_keep_press_dollar_pricing(self):
		self.assertNotIn("Site Plan", self.hooks.extend_doctype_class)
		self.assertNotIn(
			"press.api.site.get_site_plans", getattr(self.hooks, "override_whitelisted_methods", {})
		)

	def test_invoice_fields_are_created_on_install_and_migrate(self):
		entry = "press_tr.invoice_schema.sync_invoice_fields"
		self.assertEqual(self.hooks.after_install.count(entry), 1)
		self.assertEqual(self.hooks.after_migrate.count(entry), 1)


if __name__ == "__main__":
	unittest.main()
