# SPDX-License-Identifier: MIT
"""CC-P752 (HYB-Q02): reconcile a sales order with its deliveries, invoices, payments and returns.

The tests call `reconcile_sales_order` through `erpnext_bridge/hooks.py` as Frappe does. An
in-memory ERPNext site with a stock profile stands in for the `q02` trial tenant; a second site
stands in for the other tenant. No live site is created.

- A: the order, delivery, invoice, payment and both returns form one trace. GL rows balance and
  the customer's ledger balance and the delivered quantity lead back to those documents.
- B: a repeated event (second payment, second stock movement) or an invoice cancelled after the
  payment is reported. Unauthorized roles and the other tenant are refused before any amount.
"""

from __future__ import annotations

import copy
import importlib
import sys
import types
import unittest
from unittest.mock import patch

from platform_core.tests.test_cc_p443 import FakeDoesNotExistError, FakePermissionError, OccupancyTrialSite

ORDER, CUSTOMER, ACCOUNTANT, SALES_CLERK = "SO-0001", "CUST-A", "accountant@q02.example.test", "clerk@q02.example.test"


def _doc(doctype, name, children=(), **fields):
	return {"doctype": doctype, "name": name, "docstatus": 1, "is_return": 0, "_children": list(children), **fields}


def _gl(voucher, party=None, debit=0, credit=0, against=None):
	return {"voucher_no": voucher, "party": party, "debit": debit, "credit": credit, "against_voucher": against, "is_cancelled": 0}


def _sle(voucher, detail, qty):
	return {"voucher_no": voucher, "voucher_detail_no": detail, "actual_qty": qty, "is_cancelled": 0}


class ReconciliationSite:
	def __init__(self, with_order: bool = True):
		self.user = ACCOUNTANT
		self.roles = {ACCOUNTANT: {"Accounts User", "Sales User"}, SALES_CLERK: {"Sales User"}}
		so = {"against_sales_order": ORDER, "sales_order": ORDER, "reference_name": ORDER}
		self.docs = {"Sales Order": {ORDER: _doc("Sales Order", ORDER, company="Q02 A", customer=CUSTOMER, currency="TRY", grand_total=1000, total_qty=10)}} if with_order else {}
		self.docs |= {
			"Delivery Note": {"DN-1": _doc("Delivery Note", "DN-1", [so]), "DN-2": _doc("Delivery Note", "DN-2", [so], is_return=1, return_against="DN-1")},
			"Sales Invoice": {"SI-1": _doc("Sales Invoice", "SI-1", [so], grand_total=1000), "SI-2": _doc("Sales Invoice", "SI-2", [so], is_return=1, return_against="SI-1", grand_total=-200)},
			"Payment Entry": {"PE-1": _doc("Payment Entry", "PE-1", [{"reference_name": "SI-1"}], payment_type="Receive", paid_amount=800)},
		} if with_order else {}
		self.gl = [
			_gl("DN-1", debit=600), _gl("DN-1", credit=600), _gl("DN-2", debit=120), _gl("DN-2", credit=120),
			_gl("SI-1", CUSTOMER, debit=1000, against="SI-1"), _gl("SI-1", credit=1000),
			_gl("SI-2", CUSTOMER, credit=200, against="SI-1"), _gl("SI-2", debit=200),
			_gl("PE-1", CUSTOMER, credit=800, against="SI-1"), _gl("PE-1", debit=800),
		]
		self.sle = [_sle("DN-1", "DNI-1", -10), _sle("DN-2", "DNI-2", 2)]

	def has_permission(self, doctype, ptype="read", doc=None, **_kw):
		needed = "Accounts User" if doctype in {"GL Entry", "Stock Ledger Entry", "Payment Entry"} else "Sales User"
		return ptype == "read" and needed in self.roles.get(self.user, ())

	def get_doc(self, doctype, name):
		if name not in self.docs.get(doctype, {}):
			raise FakeDoesNotExistError(f"{doctype} {name}")
		return types.SimpleNamespace(**self.docs[doctype][name])

	def get_list(self, doctype, filters=None, fields=None, **_kw):
		if not self.has_permission(doctype):
			raise FakePermissionError(doctype)
		if isinstance(filters, dict):
			rows = [row for row in (self.gl if doctype == "GL Entry" else self.sle) if row["voucher_no"] in filters["voucher_no"][1] and row["is_cancelled"] == filters["is_cancelled"]]
		else:
			(_child, field, _op, names), (_dt, _status, _eq, status) = filters
			rows = [row for row in self.docs.get(doctype, {}).values() if row["docstatus"] in status and any(child_row.get(field) in names for child_row in row["_children"])]
		return [{key: row.get(key) for key in fields} for row in rows]

	@staticmethod
	def throw(message, exc):
		raise exc(message)

	def frappe(self):
		module = types.ModuleType("frappe")
		module.PermissionError, module.DoesNotExistError = FakePermissionError, FakeDoesNotExistError
		module.get_doc, module.get_list, module.has_permission = self.get_doc, self.get_list, self.has_permission
		module.whitelist = lambda methods=None: lambda fn: setattr(fn, "whitelisted", True) or fn
		module.throw = self.throw
		vars(module)["_"] = lambda text: text
		return module


class TestSalesOrderReconciliation(unittest.TestCase):
	def reconcile(self, site: ReconciliationSite) -> dict:
		hooks = OccupancyTrialSite().bridge_hooks()
		target = hooks["app_module_actions"]["reconcile_sales_order"]
		self.assertIn(target, hooks["website_user_allowed_methods"])
		with patch.dict(sys.modules, {"frappe": site.frappe()}):
			for loaded in [name for name in sys.modules if name.startswith("erpnext_bridge")]:
				sys.modules.pop(loaded)
			module_name, _dot, function = target.rpartition(".")
			endpoint = getattr(importlib.import_module(module_name), function)
			self.assertTrue(endpoint.whitelisted)
			return endpoint(sales_order=ORDER)

	def issues(self, site: ReconciliationSite) -> set[tuple[str, str]]:
		reply = self.reconcile(site)
		self.assertFalse(reply["matched"])
		return {(issue["code"], issue["voucher"]) for issue in reply["issues"]}

	def test_cc_p752_a_order_trace_matches_gl_stock_and_customer_balance(self):
		reply = self.reconcile(ReconciliationSite())
		self.assertEqual(reply["issues"], [])
		self.assertTrue(reply["matched"])
		self.assertEqual(
			[(row["doctype"], row["name"], row["return_against"]) for row in reply["documents"]],
			[("Delivery Note", "DN-1", None), ("Delivery Note", "DN-2", "DN-1"), ("Sales Invoice", "SI-1", None),
			 ("Sales Invoice", "SI-2", "SI-1"), ("Payment Entry", "PE-1", None)],
		)
		self.assertEqual(reply["party_balance"], {"ledger": "0.00", "documents": "0.00"})
		self.assertEqual(reply["stock"], {"ordered": "10", "delivered": "8"})

	def test_cc_p752_b_repeated_event_is_reported_as_second_payment_and_stock_movement(self):
		site = ReconciliationSite()
		site.docs["Payment Entry"]["PE-2"] = copy.deepcopy(site.docs["Payment Entry"]["PE-1"]) | {"name": "PE-2"}
		site.gl += [_gl("PE-2", CUSTOMER, credit=800, against="SI-1"), _gl("PE-2", debit=800)]
		site.sle.append(_sle("DN-1", "DNI-1", -10))
		self.assertEqual(
			self.issues(site),
			{("duplicate_payment", "PE-2"), ("duplicate_stock_movement", "DN-1"), ("over_delivery", ORDER)},
		)

	def test_cc_p752_b_invoice_cancelled_after_payment_leaves_unlinked_payment(self):
		site = ReconciliationSite()
		site.docs["Sales Invoice"]["SI-1"]["docstatus"] = 2
		for row in site.gl:
			row["is_cancelled"] = int(row["voucher_no"] == "SI-1")
		self.assertIn(("unlinked_ledger_row", "PE-1"), self.issues(site))

	def test_cc_p752_b_unbalanced_voucher_is_reported(self):
		site = ReconciliationSite()
		site.gl.append(_gl("SI-2", debit="0.01"))
		self.assertEqual(self.issues(site), {("unbalanced_voucher", "SI-2")})

	def test_cc_p752_unauthorized_role_and_other_tenant_are_refused(self):
		clerk = ReconciliationSite()
		clerk.user = SALES_CLERK
		for site in (clerk, ReconciliationSite(with_order=False)):
			with self.assertRaises(FakePermissionError) as refusal:
				self.reconcile(site)
			self.assertNotIn("1000", str(refusal.exception))


if __name__ == "__main__":
	unittest.main()
