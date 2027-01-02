# SPDX-License-Identifier: MIT
"""CC-P679: Journal Entry debit, credit and cancel integrity against the General Ledger.

Expected behaviour from task CC-P679 and `contracts/erpnext_bridge.openapi.yaml`:

- CC-P679-A: submitting a Journal Entry posts GL Entry rows equal to its lines. Cancelling it adds
  reverse rows, so every account nets to zero.
- CC-P679-B: an unbalanced entry is refused and the ledger stays untouched. The bridge never writes a
  GL Entry row. A user without the role, or from the other company, changes nothing.

The fake ERPNext below follows `journal_entry.py` (`validate_total_debit_and_credit`) and
`general_ledger.py` (`make_reverse_gl_entries`) of ERPNext commit 3eb2a94.

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p679 -v)
"""

from __future__ import annotations

import ast
import copy
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
BRIDGE_APP = REPO / "apps" / "erpnext_bridge"
for app_path in (REPO / "apps" / "platform_core", BRIDGE_APP):
	if str(app_path) not in sys.path:
		sys.path.insert(0, str(app_path))

COMPANY_A, COMPANY_B = "Demo Company A", "Demo Company B"
ACCOUNTANT_A = "accountant-a@cc-p679.example.test"
ACCOUNTANT_B = "accountant-b@cc-p679.example.test"
STAFF_A = "staff-a@cc-p679.example.test"
CASH, BANK = "Cash - DCA", "Bank - DCA"


class FakePermissionError(Exception):
	http_status_code = 403


class FakeValidationError(Exception):
	http_status_code = 417


class FakeJournalEntry:
	"""Draft Journal Entry whose submit and cancel act like ERPNext 16."""

	def __init__(self, site: JournalTrialSite, name: str, company: str, lines: list[dict]):
		self._site, self.name, self.company, self.docstatus = site, name, company, 0
		self.accounts = lines

	def get(self, key: str, default=None):
		return getattr(self, key, default)

	def submit(self) -> None:
		if sum(line["debit"] for line in self.accounts) != sum(line["credit"] for line in self.accounts):
			raise FakeValidationError("Total Debit must be equal to Total Credit.")
		for line in self.accounts:
			self._site.post(self, line["account"], line["debit"], line["credit"], 0)
		self.docstatus = 1

	def cancel(self) -> None:
		originals = [row for row in self._site.gl if row["voucher_no"] == self.name]
		for row in originals:
			row["is_cancelled"] = 1
			self._site.post(self, row["account"], row["credit"], row["debit"], 1)
		self.docstatus = 2


class JournalTrialSite:
	"""Two companies on one tenant site, with an allowed and an unallowed role."""

	def __init__(self):
		self.user = ACCOUNTANT_A
		self.gl: list[dict] = []
		self.entries = {
			"ACC-JV-A-1": FakeJournalEntry(
				self, "ACC-JV-A-1", COMPANY_A,
				[{"account": CASH, "debit": 250.0, "credit": 0.0}, {"account": BANK, "debit": 0.0, "credit": 250.0}],
			),
			"ACC-JV-A-2": FakeJournalEntry(
				self, "ACC-JV-A-2", COMPANY_A,
				[{"account": CASH, "debit": 300.0, "credit": 0.0}, {"account": BANK, "debit": 0.0, "credit": 290.0}],
			),
		}

	def post(self, entry, account, debit, credit, is_cancelled) -> None:
		self.gl.append({
			"voucher_type": "Journal Entry", "voucher_no": entry.name, "company": entry.company,
			"account": account, "debit": debit, "credit": credit, "is_cancelled": is_cancelled,
		})

	def has_permission(self, doctype, ptype="read", doc=None, throw=False, **_kwargs) -> bool:
		company = getattr(doc, "company", doc)
		allowed = {
			ACCOUNTANT_A: (COMPANY_A, {"Journal Entry", "GL Entry", "Company"}),
			ACCOUNTANT_B: (COMPANY_B, {"Journal Entry", "GL Entry", "Company"}),
			STAFF_A: (COMPANY_A, {"Company"}),
		}.get(self.user)
		permitted = bool(allowed) and doctype in allowed[1] and company in (None, allowed[0])
		if not permitted and throw:
			raise FakePermissionError(f"{self.user} may not {ptype} {doctype}")
		return permitted

	def get_list(self, doctype, filters, fields):
		if doctype != "GL Entry":
			raise FakePermissionError(f"The bridge may list only GL Entry, not {doctype}.")
		rows = [
			row for row in self.gl
			if all(row.get(field_name) == expected for field_name, expected in filters.items())
		]
		return [{field: row[field] for field in fields} for row in rows]

	def runtime_modules(self) -> dict[str, types.ModuleType]:
		runtime = types.ModuleType("frappe")
		runtime.session = types.SimpleNamespace(user=self.user)
		runtime.local = types.SimpleNamespace()
		runtime._ = lambda text: text
		runtime.PermissionError, runtime.ValidationError = FakePermissionError, FakeValidationError
		runtime.get_installed_apps = lambda: ["frappe", "erpnext", "platform_core", "erpnext_bridge"]
		runtime.get_doc = lambda doctype, name: self.entries[name]
		runtime.has_permission = self.has_permission

		def throw(message, exc=FakeValidationError):
			raise exc(message)

		runtime.throw = throw
		runtime.get_list = self.get_list
		runtime.whitelist = lambda *_args, **_kwargs: lambda fn: fn
		# No `db`, `new_doc` or `get_all`: any direct ledger write or unchecked read fails here.
		return {"frappe": runtime}


class JournalTrialCase(unittest.TestCase):
	def call_bridge(self, site: JournalTrialSite, action: str, **params) -> dict:
		"""Call the endpoint that the `app_module_actions` hook binds to `action`."""
		hooks = ast.literal_eval(
			next(
				node.value
				for node in ast.parse((BRIDGE_APP / "erpnext_bridge" / "hooks.py").read_text()).body
				if isinstance(node, ast.Assign) and node.targets[0].id == "app_module_actions"
			)
		)
		module_name, _dot, fn_name = hooks[action].rpartition(".")
		with patch.dict(sys.modules, site.runtime_modules()):
			for loaded in [name for name in sys.modules if name.startswith("erpnext_bridge")]:
				sys.modules.pop(loaded)
			return getattr(importlib.import_module(module_name), fn_name)(**params)


class JournalLedgerAcceptanceTest(JournalTrialCase):
	def test_cc_p679_a_submit_and_cancel_match_general_ledger(self):
		site = JournalTrialSite()
		posted = self.call_bridge(site, "submit_journal_entry", name="ACC-JV-A-1")
		self.assertEqual(posted["docstatus"], 1)
		self.assertEqual(posted["ledger_net_by_account"], {BANK: "-250.00", CASH: "250.00"})
		self.assertEqual(len([row for row in site.gl if row["is_cancelled"] == 0]), 2)

		reversed_entry = self.call_bridge(site, "cancel_journal_entry", name="ACC-JV-A-1")
		self.assertEqual(reversed_entry["docstatus"], 2)
		self.assertEqual(reversed_entry["ledger_rows"], 4)
		self.assertEqual(reversed_entry["ledger_net_by_account"], {})
		self.assertTrue(all(row["is_cancelled"] == 1 for row in site.gl))

	def test_cc_p679_b_unbalanced_entry_is_refused_and_ledger_untouched(self):
		from platform_core.sdk.business_documents import BusinessDocumentRequestError

		site = JournalTrialSite()
		with self.assertRaises(BusinessDocumentRequestError) as refusal:
			self.call_bridge(site, "submit_journal_entry", name="ACC-JV-A-2")
		self.assertIn("Total Debit must be equal to Total Credit", str(refusal.exception))
		self.assertIn("10.00", str(refusal.exception))
		self.assertEqual(site.gl, [])
		self.assertEqual(site.entries["ACC-JV-A-2"].docstatus, 0)

	def test_cc_p679_b_unallowed_role_and_other_company_change_nothing(self):
		for caller in (STAFF_A, ACCOUNTANT_B, "Guest"):
			site = JournalTrialSite()
			site.user = caller
			with self.assertRaises(FakePermissionError):
				self.call_bridge(site, "submit_journal_entry", name="ACC-JV-A-1")
			self.assertEqual((site.gl, site.entries["ACC-JV-A-1"].docstatus), ([], 0))

	def test_cc_p679_b_ledger_that_differs_from_the_entry_is_refused(self):
		site = JournalTrialSite()
		entry = site.entries["ACC-JV-A-1"]
		entry.submit = lambda: (site.post(entry, CASH, 250.0, 0.0, 0), setattr(entry, "docstatus", 1))
		with self.assertRaises(Exception) as refusal:
			self.call_bridge(site, "submit_journal_entry", name="ACC-JV-A-1")
		# The module is reloaded per call, so the class is compared by name.
		self.assertEqual(type(refusal.exception).__name__, "LedgerMismatchError")

	def test_cc_p679_b_bridge_source_never_writes_a_gl_entry(self):
		source = (BRIDGE_APP / "erpnext_bridge" / "journal.py").read_text()
		called = {
			node.func.attr for node in ast.walk(ast.parse(source))
			if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
		}
		self.assertFalse(called & {"insert", "save", "sql", "set_value", "delete", "db_set", "new_doc"})


if __name__ == "__main__":
	unittest.main()
