# SPDX-License-Identifier: MIT
"""CC-P683: match a Bank Transaction with one Payment Entry through ERPNext's Bank Reconciliation Tool.

- A: one exact Payment Entry closes the transaction, and a second run returns the same result.
- B: an account of another company or several equal candidates never close the transaction.

The fake tool follows ERPNext 16.64.1 `bank_reconciliation_tool.py` (`get_linked_payments` with
`exact_match`, and `reconcile_vouchers`, which refuses an already reconciled transaction).

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p683 -v)
"""

from __future__ import annotations

import ast
import copy
import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

BRIDGE_APP = Path(__file__).resolve().parents[4] / "apps" / "erpnext_bridge"
for app_path in (BRIDGE_APP.parent / "platform_core", BRIDGE_APP):
	if str(app_path) not in sys.path:
		sys.path.insert(0, str(app_path))

TOOL = "erpnext.accounts.doctype.bank_reconciliation_tool.bank_reconciliation_tool"
ACCOUNTANT, CLERK = "accountant@fin06.example.test", "clerk@fin06.example.test"
# Accountant with write permission only on documents of company Beta.
ACCOUNTANT_BETA = "accountant.beta@fin06.example.test"


class FakePermissionError(Exception):
	http_status_code = 403


class TrialSite:
	"""One tenant site with two companies, an accountant and a clerk without write permission."""

	def __init__(self, bank_company="Alpha", payments=(("ACC-PAY-0001", "Alpha"),)):
		self.user, self.reconcile_calls = ACCOUNTANT, 0
		self.tables = {
			"Bank Account": {"Main - A": {"company": bank_company, "account": f"Bank - {bank_company}"}},
			"Bank Transaction": {
				"BT-0001": {
					"company": "Alpha",
					"bank_account": "Main - A",
					"deposit": 1250.0,
					"withdrawal": 0.0,
					"unallocated_amount": 1250.0,
					"status": "Unreconciled",
					"payment_entries": [],
				}
			},
			"Payment Entry": {
				name: {
					"company": company,
					"paid_to": f"Bank - {company}",
					"received_amount": 1250.0,
					"posting_date": "2026-12-20",
					"clearance_date": None,
					"docstatus": 1,
				}
				for name, company in payments
			},
		}

	def has_permission(self, doctype, ptype="read", doc=None, throw=False, **_kwargs):
		beta_only = self.user == ACCOUNTANT_BETA and (doc is None or doc.get("company") == "Beta")
		allowed = self.user == ACCOUNTANT or beta_only or ptype == "read"
		if not allowed and throw:
			raise FakePermissionError(f"No {ptype} permission on {doctype}")
		return allowed

	def throw(self, message, exc):
		raise exc(message)

	def get_linked_payments(self, name, document_types=None, from_date=None, to_date=None):
		transaction = self.tables["Bank Transaction"][name]
		gl_account = self.tables["Bank Account"][transaction["bank_account"]]["account"]
		return [
			{"rank": 3, "doctype": "Payment Entry", "name": pe_name, "paid_amount": row["received_amount"]}
			for pe_name, row in self.tables["Payment Entry"].items()
			if row["paid_to"] == gl_account
			and row["clearance_date"] is None
			and "exact_match" in document_types
			and row["received_amount"] == transaction["unallocated_amount"]
			and from_date <= row["posting_date"] <= to_date
		]

	def reconcile_vouchers(self, name, vouchers):
		self.has_permission("Bank Transaction", "write", throw=True)
		self.reconcile_calls += 1
		transaction = self.tables["Bank Transaction"][name]
		if transaction["unallocated_amount"] <= 0:
			raise ValueError(f"Bank Transaction {name} is already fully reconciled")
		for voucher in json.loads(vouchers):
			transaction["payment_entries"].append(
				{"payment_document": voucher["payment_doctype"], "payment_entry": voucher["payment_name"]}
			)
			transaction["unallocated_amount"] -= voucher["amount"]
			self.tables["Payment Entry"][voucher["payment_name"]]["clearance_date"] = "2026-12-21"
		transaction["status"] = "Reconciled" if transaction["unallocated_amount"] <= 0 else "Unreconciled"

	def get_doc(self, doctype, name):
		fields = self.tables[doctype][name]
		rows = [types.SimpleNamespace(**row) for row in fields.get("payment_entries", [])]
		return types.SimpleNamespace(
			doctype=doctype,
			name=name,
			get=lambda key, default=None: rows if key == "payment_entries" else fields.get(key, default),
		)

	def runtime(self):
		frappe = types.ModuleType("frappe")
		frappe.PermissionError, frappe.DoesNotExistError = FakePermissionError, LookupError
		frappe._ = lambda text: text
		frappe.throw = self.throw
		frappe.session = types.SimpleNamespace(user=self.user)
		frappe.get_installed_apps = lambda: ["frappe", "erpnext", "platform_core", "erpnext_bridge"]
		frappe.has_permission, frappe.get_doc, frappe.whitelist = (
			self.has_permission,
			self.get_doc,
			(lambda **_kwargs: lambda fn: fn),
		)
		frappe.db = types.SimpleNamespace(
			get_value=lambda doctype, name, field: self.tables[doctype][name][field]
		)
		tool = {
			f"{TOOL}.get_linked_payments": self.get_linked_payments,
			f"{TOOL}.reconcile_vouchers": self.reconcile_vouchers,
		}
		frappe.get_attr = tool.__getitem__
		return frappe


def call_match(site, **params):
	"""Call the bridge action registered in hooks.py, like a module does."""
	tree = ast.parse((BRIDGE_APP / "erpnext_bridge" / "hooks.py").read_text(encoding="utf-8"))
	hooks = {
		node.targets[0].id: ast.literal_eval(node.value)
		for node in tree.body
		if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
	}
	module_name, _dot, action = hooks["app_module_actions"]["match_bank_transaction"].rpartition(".")
	with patch.dict(sys.modules, {"frappe": site.runtime()}):
		module = importlib.reload(importlib.import_module(module_name))
		return getattr(module, action)(
			bank_transaction="BT-0001", from_date="2026-12-01", to_date="2026-12-31", **params
		)


class BankTransactionMatchingTest(unittest.TestCase):
	"""Call the bridge action registered in hooks.py, like a module does."""

	def match(self, site, **params):
		return call_match(site, **params)

	def test_single_payment_entry_matches_and_second_run_returns_same_result(self):
		site = TrialSite()
		first = self.match(site)
		second = self.match(site)
		self.assertEqual(
			(first["outcome"], first["payment_entry"], first["status"]),
			("matched", "ACC-PAY-0001", "Reconciled"),
		)
		self.assertEqual({**second, "replayed": False}, first)
		self.assertTrue(second["replayed"])
		self.assertEqual(site.reconcile_calls, 1)
		self.assertEqual(len(site.tables["Bank Transaction"]["BT-0001"]["payment_entries"]), 1)

	def test_foreign_company_account_and_ambiguous_match_stay_open(self):
		cases = {
			"foreign_company": TrialSite(bank_company="Beta", payments=(("ACC-PAY-0009", "Beta"),)),
			"ambiguous": TrialSite(payments=(("ACC-PAY-0001", "Alpha"), ("ACC-PAY-0002", "Alpha"))),
		}
		for outcome, site in cases.items():
			with self.subTest(outcome=outcome):
				before = copy.deepcopy(site.tables)
				reply = self.match(site)
				self.assertEqual((reply["outcome"], reply["payment_entry"]), (outcome, None))
				self.assertEqual(site.tables, before)
				self.assertEqual(site.reconcile_calls, 0)

	def test_clerk_without_write_permission_is_refused(self):
		site = TrialSite()
		site.user = CLERK
		before = copy.deepcopy(site.tables)
		with self.assertRaises(FakePermissionError):
			self.match(site)
		self.assertEqual(site.tables, before)


if __name__ == "__main__":
	unittest.main()
