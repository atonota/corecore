# SPDX-License-Identifier: MIT
"""CC-P702 (Utopia HYB-PRICE02): ERPNext decides between a coupon and a promotional scheme.

Expected behaviour comes from task CC-P702:

- CC-P702-A: a Promotional Scheme rule and a Coupon Code rule match the same order line. The draft
  keeps the result ERPNext chose. The bridge only forwards the coupon code; it computes no discount.
- CC-P702-B: an expired coupon or a repeated request never opens a second discount.

The trial ERPNext below follows ERPNext v16.64.1 (the tenant image pin in dev/Dockerfile.tenant):

- `erpnext/accounts/doctype/pricing_rule/utils.py:955` `validate_coupon_code` refuses an expired
  coupon; `sales_order.py:315` calls it during validation of the draft.
- `erpnext/accounts/doctype/pricing_rule/pricing_rule.py:582` skips a coupon-based rule unless the
  document's coupon points to it; the remaining rules compete by priority.

Two isolated tenants and an allowed and a read-only role are used. No live ERPNext is called.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p702 -v)
"""

from __future__ import annotations

import copy
import unittest
import uuid
from datetime import date, timedelta

from platform_core.tests.test_cc_p379 import (
	ACCOUNTANT,
	MODULE,
	FakePermissionError,
	VIEWER,
	TrialSiteCase,
	erpnext_site,
)

COUPON = "NEWYEAR20"
EXPIRED = "XMAS15"
SCHEME_RULE = "PRLE-SCHEME-10"
COUPON_RULE = "PRLE-COUPON-20"
ORDER_VALUES = {
	"customer": "Demo Musteri AS",
	"company": "Demo Sirket",
	"delivery_date": "2027-01-20",
	"items": [{"item_code": "SERVICE-001", "qty": "2"}],
}


class FakeValidationError(Exception):
	http_status_code = 417


class TrialErpnext:
	"""The pricing part of ERPNext v16.64.1 that runs when a Sales Order draft is validated."""

	def __init__(self, coupons: dict[str, dict]):
		self.coupons = coupons
		self.rules = {
			# Made by a Promotional Scheme; it matches every order of the item.
			SCHEME_RULE: {"discount_percentage": 10.0, "priority": 1, "coupon_code_based": 0},
			COUPON_RULE: {"discount_percentage": 20.0, "priority": 2, "coupon_code_based": 1},
		}

	def validate(self, document):
		if document["doctype"] != "Sales Order":
			return
		code = document.get("coupon_code")
		coupon = self.coupons.get(code) if code else None
		if code and coupon is None:
			raise FakeValidationError(f"Could not find Coupon Code: {code}")
		if coupon and coupon["valid_upto"] < date.today():
			raise FakeValidationError("Sorry, this coupon code's validity has expired")
		for row in document["items"]:
			for name in ("discount_percentage", "pricing_rules"):
				if name in row:
					raise AssertionError(f"The bridge must not send {name}; ERPNext sets it.")
			rules = [
				(rule["priority"], name, rule)
				for name, rule in self.rules.items()
				if not rule["coupon_code_based"] or (coupon and coupon["pricing_rule"] == name)
			]
			_priority, name, rule = max(rules)
			row["discount_percentage"] = rule["discount_percentage"]
			row["pricing_rules"] = name


def pricing_site(coupons: dict[str, dict] | None = None):
	today = date.today()
	site = erpnext_site()
	site.grants[ACCOUNTANT] = {("Sales Order", "create"), ("Sales Order", "read")}
	site.grants[VIEWER] = {("Sales Order", "read")}
	if coupons is None:
		coupons = {
			COUPON: {"pricing_rule": COUPON_RULE, "valid_upto": today + timedelta(days=30)},
			EXPIRED: {"pricing_rule": COUPON_RULE, "valid_upto": today - timedelta(days=1)},
		}
	site.before_insert_hook = TrialErpnext(coupons).validate
	return site


class CouponCase(TrialSiteCase):
	def ask_order(self, site, key: str, coupon: str | None = None, **extra):
		values = copy.deepcopy(ORDER_VALUES) | extra
		if coupon is not None:
			values["coupon_code"] = coupon
		return self.request(
			site,
			lambda contract: contract.current_business_documents().create_draft(
				"sales_order", key, values, module=MODULE
			),
		)

	def discounts(self, site) -> list[tuple[str, float, str]]:
		return [
			(order.get("coupon_code"), row["discount_percentage"], row["pricing_rules"])
			for order in site.records("Sales Order")
			for row in order["items"]
		]


class CouponPriorityTest(CouponCase):
	"""CC-P702-A: the ERPNext choice between a scheme and a coupon stays on the draft."""

	def test_coupon_and_scheme_conflict_keeps_erpnext_result(self):
		site = pricing_site()
		receipt = self.ask_order(site, str(uuid.uuid4()), COUPON)

		self.assertEqual(self.discounts(site), [(COUPON, 20.0, COUPON_RULE)])
		self.assertEqual(site.records("Sales Order")[0]["name"], receipt.name)

	def test_order_without_coupon_keeps_the_scheme_result(self):
		site = pricing_site()
		self.ask_order(site, str(uuid.uuid4()))

		self.assertEqual(self.discounts(site), [(None, 10.0, SCHEME_RULE)])

	def test_module_cannot_set_its_own_discount(self):
		site = pricing_site()
		for field in ("discount_percentage", "pricing_rules", "ignore_pricing_rule"):
			with self.subTest(field=field):
				values = {**ORDER_VALUES, "coupon_code": COUPON, field: "50"}
				self.refused(site, "BusinessDocumentRequestError", "sales_order", str(uuid.uuid4()), values)
		self.assertEqual(site.records("Sales Order"), [])

	def test_quotation_and_invoice_forward_the_coupon_to_erpnext(self):
		site = pricing_site()
		site.grants[ACCOUNTANT] |= {("Quotation", "create"), ("Sales Invoice", "create")}
		values = {"customer": "Demo Musteri AS", "items": ORDER_VALUES["items"], "coupon_code": COUPON}
		for kind, doctype in (("quotation", "Quotation"), ("sales_invoice", "Sales Invoice")):
			with self.subTest(kind=kind):
				self.request(
					site,
					lambda contract, kind=kind: contract.current_business_documents().create_draft(
						kind, str(uuid.uuid4()), copy.deepcopy(values), module=MODULE
					),
				)
				self.assertEqual(site.records(doctype)[0]["coupon_code"], COUPON)


class CouponBoundaryTest(CouponCase):
	"""CC-P702-B: an expired coupon or a repeated request opens no second discount."""

	def test_expired_coupon_opens_no_discount(self):
		site = pricing_site()
		key = str(uuid.uuid4())
		for _attempt in range(2):
			with self.assertRaisesRegex(FakeValidationError, "expired"):
				self.ask_order(site, key, EXPIRED)
		self.assertEqual(site.records("Sales Order"), [])
		self.assertEqual(site.records("ERB Operation"), [])

	def test_repeated_coupon_request_opens_no_second_discount(self):
		site = pricing_site()
		key = str(uuid.uuid4())
		first = self.ask_order(site, key, COUPON)
		second = self.ask_order(site, key, COUPON)

		self.assertTrue(second.replayed)
		self.assertEqual(second.name, first.name)
		self.assertEqual(self.discounts(site), [(COUPON, 20.0, COUPON_RULE)])
		self.refused(
			site, "OperationKeyReusedError", "sales_order", key, {**ORDER_VALUES, "coupon_code": EXPIRED}
		)
		self.assertEqual(len(site.records("Sales Order")), 1)


class TenantAndRoleTest(CouponCase):
	"""The coupon of one tenant is unknown on the other; a read-only role opens nothing."""

	def test_coupon_of_other_tenant_is_refused(self):
		other = pricing_site(coupons={})
		with self.assertRaisesRegex(FakeValidationError, "Could not find"):
			self.ask_order(other, str(uuid.uuid4()), COUPON)
		self.assertEqual(other.records("Sales Order"), [])

	def test_read_only_role_opens_no_discounted_order(self):
		site = pricing_site()
		site.user = VIEWER
		with self.assertRaises(FakePermissionError):
			self.ask_order(site, str(uuid.uuid4()), COUPON)
		self.assertEqual(site.records("Sales Order"), [])


if __name__ == "__main__":
	unittest.main()
