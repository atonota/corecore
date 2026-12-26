# SPDX-License-Identifier: AGPL-3.0
"""Country prices on the public catalog of an isolated test site."""

import unittest
from unittest.mock import Mock

from rate_stubs import FakeFrappe, load


class CountryCatalogTest(unittest.TestCase):
	def setUp(self):
		site = FakeFrappe(self)
		(self.plans,) = load(self, site, "press_tr.plans")
		self.plans.exchange_rates.current_rate = Mock(return_value=None)
		self.plans.frappe.get_all = Mock(
			return_value=[{"parent": "press-tr-starter", "fixed_price": "19.99"}]
		)

	def test_only_the_listed_plan_gets_the_german_price(self):
		plans = {row["name"]: row for row in self.plans.public_plans("DE", "EUR")}
		starter = plans["press-tr-starter"]
		self.assertEqual((starter["price"], starter["currency"]), (19.99, "EUR"))
		growth = plans["press-tr-growth"]
		self.assertEqual((growth["price"], growth["currency"]), (growth["price_usd"], "USD"))
		self.assertIsNone(plans["press-tr-enterprise"]["price"])

	def test_default_catalog_never_queries_the_book(self):
		for row in self.plans.public_plans():
			self.assertEqual(row["currency"], "USD")
			self.assertNotIn("price", row)
		self.plans.frappe.get_all.assert_not_called()
