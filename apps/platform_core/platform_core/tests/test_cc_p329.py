# SPDX-License-Identifier: MIT
"""CC-P329: a billing country that differs from the card country sends the purchase to review.

Expected behaviour comes from task CC-P329 and the GILT list (document 2, group 6):

- CC-P329-A: billing country `TR`, card country `US`. The purchase goes on and a review record
  is opened.
- CC-P329-B: billing country `DE`, card country `FR`. Both are in the EU, so no review record is
  opened (EU geo-blocking regulation).
- CC-P329-C: the card country is not known. The purchase goes on and the result is `unknown`.

The card country comes from the fake payment answer of the provider (`cardCountry`). The tests
call `create_in_open_market`, the place where the product completes a purchase. Each test uses its
own sample data. When no Frappe bench is installed, only the framework boundary is stood in.
"""

import importlib
import importlib.util
import itertools
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

# ToDo stands in for the purchase record, so a bench run can count the purchases.
DOCTYPE = "ToDo"
MARKER = "cc-p329 purchase"
REVIEW = "PLT Country Review"


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in the Frappe boundary when no bench is installed."""

	class ValidationError(Exception):
		pass

	def throw(message, exc=ValidationError):
		raise exc(message)

	saved = []
	numbers = itertools.count(1)

	class Doc(dict):
		def insert(self, ignore_permissions=False):
			self["name"] = f"{self['doctype']}-{next(numbers)}"
			saved.append(self)
			return self

		def __getattr__(self, field):
			try:
				return self[field]
			except KeyError as error:
				raise AttributeError(field) from error

	def count(doctype, filters=None):
		return sum(
			1
			for doc in saved
			if doc["doctype"] == doctype
			and all(doc.get(field) == wanted for field, wanted in (filters or {}).items())
		)

	frappe_mod = types.ModuleType("frappe")
	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.now_datetime = lambda: None
	frappe_mod.__dict__.update(
		_=lambda text, context=None: text,
		ValidationError=ValidationError,
		throw=throw,
		local=types.SimpleNamespace(response={}),
		conf={},
		get_doc=Doc,
		utils=frappe_utils,
		saved_docs=saved,
		db=types.SimpleNamespace(count=count),
	)
	return {"frappe": frappe_mod, "frappe.utils": frappe_utils}


def _load():
	if REAL_FRAPPE:
		import frappe

		return (
			frappe,
			importlib.import_module("platform_core.market_gate"),
			importlib.import_module("platform_core.country_check"),
		)
	stand_ins = _stand_ins()
	with patch.dict(sys.modules, stand_ins):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		for name in (
			"platform_core.market_gate",
			"platform_core.country_check",
			"platform_core.billing_identity",
		):
			sys.modules.pop(name, None)
		gate = importlib.import_module("platform_core.market_gate")
		check = importlib.import_module("platform_core.country_check")
	return stand_ins["frappe"], gate, check


frappe, market_gate, country_check = _load()


def payment_answer(card_country):
	"""A made up payment answer of the provider. Only the card country matters here."""
	answer = {"status": "success", "paymentStatus": "SUCCESS", "binNumber": "554960"}
	if card_country is not None:
		answer["cardCountry"] = card_country
	return answer


class CCP329Test(unittest.TestCase):
	def setUp(self):
		if REAL_FRAPPE:
			frappe.set_user("Administrator")
			frappe.db.delete(DOCTYPE, {"description": MARKER})
			frappe.db.delete(REVIEW, {"purchase_doctype": DOCTYPE})
		else:
			frappe.saved_docs.clear()
		frappe.local.response = frappe._dict() if REAL_FRAPPE else {}

	def purchases(self):
		return frappe.db.count(DOCTYPE, {"description": MARKER})

	def reviews(self, purchase=None):
		filters = {"purchase_doctype": DOCTYPE}
		if purchase is not None:
			filters["purchase_name"] = purchase.name
		return frappe.db.count(REVIEW, filters)

	def buy(self, billing_country, card_country, usage_country=None):
		# Every test buys in the TR market. Only TR is open today.
		return market_gate.create_in_open_market(
			DOCTYPE,
			{"description": MARKER},
			"TR",
			billing_country=billing_country,
			payment_answer=payment_answer(card_country),
			usage_country=usage_country,
		)

	def test_cc_p329_a_tr_billing_with_us_card_goes_on_and_opens_a_review(self):
		purchase = self.buy("TR", "US")
		self.assertEqual(self.purchases(), 1)
		self.assertEqual(self.reviews(purchase), 1)
		check = frappe.local.response["country_check"]
		self.assertEqual(check["result"], "mismatch")
		self.assertEqual(check["billing_country"], "TR")
		self.assertEqual(check["card_country"], "US")
		self.assertTrue(check["review"])

	def test_cc_p329_b_de_billing_with_fr_card_opens_no_review(self):
		purchase = self.buy("DE", "FR")
		self.assertEqual(self.purchases(), 1)
		self.assertEqual(self.reviews(purchase), 0)
		check = frappe.local.response["country_check"]
		self.assertEqual(check["result"], "eu_cross_border")
		self.assertFalse(check["review"])

	def test_cc_p329_c_unknown_card_country_goes_on_with_unknown(self):
		for card_country in (None, "", "U5", "usa"):
			with self.subTest(card_country=card_country):
				frappe.local.response = frappe._dict() if REAL_FRAPPE else {}
				self.buy("TR", card_country)
				check = frappe.local.response["country_check"]
				self.assertEqual(check["result"], "unknown")
				self.assertFalse(check["review"])
		self.assertEqual(self.purchases(), 4)
		self.assertEqual(self.reviews(), 0)

	def test_same_country_is_a_match_without_review(self):
		self.buy("TR", "tr")
		self.assertEqual(frappe.local.response["country_check"]["result"], "match")
		self.assertEqual(self.reviews(), 0)

	def test_usage_country_outside_the_billing_country_opens_a_review(self):
		purchase = self.buy("TR", "TR", usage_country="US")
		self.assertEqual(self.reviews(purchase), 1)
		self.assertEqual(frappe.local.response["country_check"]["mismatched"], ["usage"])

	def test_closed_market_still_refuses_before_the_country_check(self):
		with self.assertRaises(market_gate.MarketNotOpenError):
			market_gate.create_in_open_market(
				DOCTYPE,
				{"description": MARKER},
				"DE",
				billing_country="TR",
				payment_answer=payment_answer("US"),
			)
		self.assertEqual(self.purchases(), 0)
		self.assertEqual(self.reviews(), 0)


class CompareCountriesTest(unittest.TestCase):
	"""The pure function: no database, no request, the EU list is an argument."""

	EU = frozenset({"DE", "FR", "IE"})

	def compare(self, billing, card, usage=None):
		return country_check.compare_countries(billing, card, usage, eu_members=self.EU)

	def test_results(self):
		cases = [
			(("TR", "US", None), "mismatch", ("card",)),
			(("DE", "FR", None), "eu_cross_border", ()),
			(("DE", "FR", "IE"), "eu_cross_border", ()),
			(("DE", "US", None), "mismatch", ("card",)),
			(("US", "DE", None), "mismatch", ("card",)),
			(("TR", "TR", None), "match", ()),
			(("TR", "TR", "DE"), "mismatch", ("usage",)),
			(("TR", "US", "US"), "mismatch", ("card", "usage")),
			(("TR", None, "US"), "unknown", ()),
			((None, "US", None), "unknown", ()),
		]
		for (billing, card, usage), outcome, mismatched in cases:
			with self.subTest(billing=billing, card=card, usage=usage):
				check = self.compare(billing, card, usage)
				self.assertEqual(check.outcome, outcome)
				self.assertEqual(check.mismatched, mismatched)
				self.assertEqual(check.review, outcome == "mismatch")

	def test_card_country_comes_from_the_provider_answer(self):
		self.assertEqual(country_check.card_country_from_answer({"cardCountry": " us "}), "US")
		self.assertIsNone(country_check.card_country_from_answer({}))
		self.assertIsNone(country_check.card_country_from_answer(None))

	def test_eu_list_is_the_27_member_states_of_the_contract(self):
		eu = country_check.eu_countries()
		self.assertEqual(len(eu), 27)
		self.assertIn("FR", eu)
		self.assertNotIn("TR", eu)
		self.assertNotIn("GB", eu)


if __name__ == "__main__":
	unittest.main()
