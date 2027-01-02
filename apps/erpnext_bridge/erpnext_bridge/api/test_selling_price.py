# SPDX-License-Identifier: MIT
"""Selling price through ERPNext Pricing Rule, called from the declared module action (CC-P701).

The fake Quotation stands in for ERPNext. It filters rules the way ERPNext 16.64.1 does in
`erpnext/accounts/doctype/pricing_rule/utils.py::get_other_conditions`: the company and customer
match or are blank, and the validity window applies only when the transaction date is given.
"""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from decimal import Decimal
from unittest.mock import patch

ALPHA, BETA, CUSTOMER, LIST, ITEM = "Alpha Ltd", "Beta Ltd", "Sample Customer", "Standard Selling", "ITEM-1"
SELLER, VIEWER = "seller@example.test", "viewer@example.test"
BULK = {"company": ALPHA, "customer": CUSTOMER, "price_list": LIST, "min_qty": 10, "rate": "80",
	"valid_from": "2027-01-01", "valid_upto": "2027-12-31"}
EXPIRED = BULK | {"name": "PRLE-expired", "rate": "50", "valid_from": "2026-01-01", "valid_upto": "2026-12-31"}
FOREIGN = BULK | {"name": "PRLE-beta", "company": BETA, "rate": "40"}


class FakeQuotation(types.SimpleNamespace):
	def __init__(self, site):
		super().__init__(site=site, company=None, party_name=None, transaction_date=None, items=[])

	def update(self, values):
		for key, entry in values.items():
			setattr(self, key, [types.SimpleNamespace(**row) for row in entry] if key == "items" else entry)

	def set_missing_values(self):
		for row in self.items:
			row.price_list_rate = self.site.item_prices[(self.selling_price_list, row.item_code)]
			rules = [rule for rule in self.site.rules if self.matches(rule, row)]
			best = max(rules, key=lambda rule: rule["min_qty"], default=None)
			row.rate = Decimal(best["rate"] if best else row.price_list_rate)
			row.pricing_rules = best["name"] if best else ""

	def matches(self, rule, row):
		dated = not self.transaction_date or rule["valid_from"] <= self.transaction_date <= rule["valid_upto"]
		return (rule["company"] in (self.company or "", "") and rule["customer"] in (self.party_name, "")
			and rule["price_list"] in (self.selling_price_list, "") and rule["min_qty"] <= row.qty and dated)

	def calculate_taxes_and_totals(self):
		for row in self.items:
			row.amount = row.rate * Decimal(str(row.qty))

	def insert(self):
		self.site.inserted.append(self)


class SellingPriceSite:
	def __init__(self, rules):
		self.rules = [{"name": "PRLE-bulk"} | BULK] + list(rules)
		self.item_prices = {(LIST, ITEM): "100"}
		self.inserted, self.user = [], SELLER

	def has_permission(self, doctype, ptype="read", doc=None, throw=False):
		allowed = self.user == SELLER and (doctype, doc) in {("Quotation", None), ("Company", ALPHA), ("Customer", CUSTOMER)}
		if not allowed and throw:
			raise PermissionError(doctype)
		return allowed

	def frappe_module(self):
		frappe = types.ModuleType("frappe")
		frappe.PermissionError, frappe._ = PermissionError, lambda text: text
		frappe.session = types.SimpleNamespace(user=self.user)
		frappe.has_permission, frappe.get_installed_apps = self.has_permission, lambda: ["frappe", "erpnext"]
		frappe.new_doc = lambda doctype: FakeQuotation(self) if doctype == "Quotation" else None

		def throw(message, exc=Exception):
			raise exc(message)

		frappe.throw = throw

		def whitelist(methods=None):
			return lambda function: setattr(function, "allowed_methods", methods) or function

		frappe.whitelist = whitelist
		return frappe


class SellingPriceTest(unittest.TestCase):
	def call(self, site, **params):
		defaults = {"company": ALPHA, "customer": CUSTOMER, "item_code": ITEM, "qty": "12", "price_list": LIST}
		with patch.dict(sys.modules, {"frappe": site.frappe_module()}):
			for name in [name for name in sys.modules if name.startswith("erpnext_bridge")]:
				del sys.modules[name]
			hooks = importlib.import_module("erpnext_bridge.hooks")
			path = hooks.app_module_actions["get_selling_price"]
			self.assertIn(path, hooks.website_user_allowed_methods)
			module, function = path.rsplit(".", 1)
			endpoint = getattr(importlib.import_module(module), function)
			self.assertEqual(endpoint.allowed_methods, ["GET"])
			return endpoint(**(defaults | params))

	def quotation_amount(self, site, qty, day):
		quotation = FakeQuotation(site)
		quotation.update({"company": ALPHA, "party_name": CUSTOMER, "selling_price_list": LIST,
			"transaction_date": day, "items": [{"item_code": ITEM, "qty": qty}]})
		quotation.set_missing_values()
		quotation.calculate_taxes_and_totals()
		return quotation.items[0].rate, quotation.items[0].amount

	def test_price_matches_quotation_for_customer_qty_price_list_and_date(self):
		site = SellingPriceSite([])
		for qty, expected in (("12", ("80", "960")), ("5", ("100", "500"))):
			reply = self.call(site, qty=qty, transaction_date="2027-03-01")
			self.assertEqual((reply["rate"], reply["amount"]), expected)
			self.assertEqual(tuple(map(Decimal, expected)), self.quotation_amount(site, float(qty), "2027-03-01"))
		self.assertEqual(self.call(site)["pricing_rules"], ["PRLE-bulk"])
		self.assertEqual(site.inserted, [])

	def test_expired_and_other_company_rules_are_not_applied(self):
		site = SellingPriceSite([EXPIRED, FOREIGN])
		site.rules.pop(0)
		reply = self.call(site, transaction_date="2027-03-01")
		self.assertEqual((reply["rate"], reply["amount"], reply["pricing_rules"]), ("100", "1200", []))
		self.assertEqual(self.call(site, transaction_date="2026-06-01")["rate"], "50")

	def assert_refused(self, site, **params):
		with self.assertRaises(PermissionError):
			self.call(site, **params)
		self.assertEqual(site.inserted, [])

	def test_get_selling_price_guest_denied(self):
		site = SellingPriceSite([])
		for caller in ("Guest", VIEWER):
			site.user = caller
			self.assert_refused(site)

	def test_get_selling_price_foreign_data_denied(self):
		self.assert_refused(SellingPriceSite([FOREIGN]), company=BETA)

if __name__ == "__main__":
	unittest.main()
