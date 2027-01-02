# SPDX-License-Identifier: MIT
"""CC-P686: a Work Order is completed with exactly one ERPNext Manufacture Stock Entry.

- CC-P686-A: the stock entry's raw material consumption and finished goods receipt match the Work Order.
- CC-P686-B: a failed or repeated completion never posts a second stock movement.

The test enters through the `complete_work_order` module action and whitelisted endpoint of
`erpnext_bridge`. ERPNext `make_stock_entry` (work_order.py, ERPNext 16.64.1) and the stock ledger are
represented by an in-memory trial site. No live service is called.

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p686 -v)
"""

from __future__ import annotations

import copy
from decimal import Decimal

from platform_core.tests.test_cc_p383 import (
	BUYER,
	COMPANY_ALPHA,
	OTHER_COMPANY_BUYER,
	FakePermissionError,
	FakeValidationError,
	PurchasingTrialCase,
	PurchasingTrialSite,
	TrialDocument,
	TrialFrappe,
	fresh_key,
)

from platform_core.sdk.business_documents import BusinessDocumentRequestError

WORK_ORDER = "MFG-WO-2027-00001"
MAKE_STOCK_ENTRY = "erpnext.manufacturing.doctype.work_order.work_order.make_stock_entry"


class ManufactureDocument(TrialDocument):
	"""Stock Entry whose submit fails on demand or moves stock like ERPNext StockEntry.on_submit."""

	def submit(self):
		if self._site.fail_submit:
			raise FakeValidationError("Insufficient stock in the work-in-progress warehouse.")
		super().submit()
		order = self._site.tables["Work Order"][self["work_order"]]
		order["produced_qty"] = order["produced_qty"] + self["fg_completed_qty"]
		for row in self["items"]:
			sign = 1 if row.get("t_warehouse") else -1
			self._site.ledger.append((self["name"], row["item_code"], sign * row["transfer_qty"]))
		return self


class ManufacturingFrappe(TrialFrappe):
	def get_doc(self, arg1, arg2=None, for_update=False):
		document = super().get_doc(arg1, arg2, for_update)
		if document.get("doctype") == "Stock Entry":
			return ManufactureDocument(self._site, self.db, dict(document))
		return document


class ManufacturingTrialSite(PurchasingTrialSite):
	"""Trial site with one submitted Work Order: 4 units of TABLE-01 from 16 LEG-01 and 4 TOP-01."""

	def __init__(self):
		super().__init__()
		self.fail_submit = False
		self.short_material = Decimal("0")
		self.ledger: list[tuple[str, str, Decimal]] = []
		rights = {("Work Order", "read")} | {("Stock Entry", right) for right in ("read", "create", "submit")}
		for user in (BUYER, OTHER_COMPANY_BUYER):
			self.grants[user] |= rights
		self.tables["Work Order"] = {
			WORK_ORDER: {
				"doctype": "Work Order",
				"name": WORK_ORDER,
				"company": COMPANY_ALPHA,
				"docstatus": 1,
				"status": "In Process",
				"production_item": "TABLE-01",
				"qty": Decimal("4"),
				"produced_qty": Decimal("0"),
				"required_items": [
					{"item_code": "LEG-01", "required_qty": Decimal("16")},
					{"item_code": "TOP-01", "required_qty": Decimal("4")},
				],
			}
		}

	def frappe_module(self):
		return ManufacturingFrappe(self)

	def make_stock_entry(self, work_order_id, purpose, qty=None, target_warehouse=None):
		order = self.tables["Work Order"][work_order_id]
		done = Decimal(str(qty))
		rows = [
			{
				"item_code": line["item_code"],
				"transfer_qty": line["required_qty"] * done / order["qty"] - self.short_material,
				"s_warehouse": "WIP - DS",
			}
			for line in order["required_items"]
		]
		rows.append(
			{"item_code": order["production_item"], "transfer_qty": done, "t_warehouse": "FG - DS", "is_finished_item": 1}
		)
		return {
			"doctype": "Stock Entry",
			"purpose": purpose,
			"work_order": work_order_id,
			"company": order["company"],
			"fg_completed_qty": done,
			"items": rows,
		}

	def get_attr(self, dotted_path: str):
		if dotted_path == MAKE_STOCK_ENTRY:
			return self.make_stock_entry
		return super().get_attr(dotted_path)


class WorkOrderCompletionTest(PurchasingTrialCase):
	def complete(self, site, key=None, qty="4"):
		return self.call_bridge(
			site, "complete_work_order", work_order=WORK_ORDER, qty=qty, operation_key=key or fresh_key()
		)

	def test_cc_p686_a_stock_entry_matches_work_order(self):
		site = ManufacturingTrialSite()
		reply = self.complete(site)
		self.assertTrue(reply["comparison"]["matches"])
		entry = site.tables["Stock Entry"][reply["stock_entry"]]
		self.assertEqual((entry["purpose"], entry["docstatus"]), ("Manufacture", 1))
		moved = {(code, qty) for _entry, code, qty in site.ledger}
		self.assertEqual(moved, {("LEG-01", Decimal("-16")), ("TOP-01", Decimal("-4")), ("TABLE-01", Decimal("4"))})
		self.assertEqual(site.tables["Work Order"][WORK_ORDER]["produced_qty"], Decimal("4"))

	def test_cc_p686_a_mismatched_consumption_posts_nothing(self):
		site = ManufacturingTrialSite()
		site.short_material = Decimal("1")
		with self.assertRaises(BusinessDocumentRequestError):
			self.complete(site)
		self.assertEqual((site.records("Stock Entry"), site.ledger), ([], []))

	def test_cc_p686_b_failed_completion_then_retry_posts_once(self):
		site = ManufacturingTrialSite()
		key = fresh_key()
		site.fail_submit = True
		with self.assertRaises(FakeValidationError):
			self.complete(site, key)
		self.assertEqual((site.records("Stock Entry"), site.records("ERB Operation")), ([], []))
		site.fail_submit = False
		first = self.complete(site, key)
		again = self.complete(site, key)
		self.assertTrue(again["replayed"])
		self.assertEqual(again["stock_entry"], first["stock_entry"])
		self.assertEqual(len(site.records("Stock Entry")), 1)
		self.assertEqual(len(site.ledger), 3)

	def test_cc_p686_b_second_completion_with_new_key_is_refused(self):
		site = ManufacturingTrialSite()
		self.complete(site)
		with self.assertRaises(BusinessDocumentRequestError):
			self.complete(site)
		self.assertEqual(len(site.records("Stock Entry")), 1)
		self.assertEqual(len(site.ledger), 3)

	def test_cc_p686_other_company_guest_and_other_tenant_are_refused(self):
		for user in (OTHER_COMPANY_BUYER, "Guest"):
			site = ManufacturingTrialSite()
			site.user = user
			before = copy.deepcopy(site.tables)
			with self.assertRaises(FakePermissionError):
				self.complete(site)
			self.assertEqual((site.tables, site.ledger), (before, []))
		other_tenant = ManufacturingTrialSite()
		del other_tenant.tables["Work Order"][WORK_ORDER]
		with self.assertRaises(Exception):
			self.complete(other_tenant)
		self.assertEqual(other_tenant.records("Stock Entry"), [])


del PurchasingTrialCase


if __name__ == "__main__":
	import unittest

	unittest.main()
