# SPDX-License-Identifier: MIT
"""CC-P387: a support agent without invoice permission sees no invoice amount.

Expected behaviour comes from task CC-P387:

- CC-P387-A: a support agent without invoice permission opens a ticket. The customer name is
  visible. No invoice amount is visible.
- CC-P387-B: the same agent asks an endpoint for the amount directly. The request is refused.

The isolated `cc-p387` trial site has ERPNext, Helpdesk v16.4.0 and `erpnext_bridge`. Its ERPNext
integration is on: Helpdesk links the HD Customer to the ERPNext Customer and mirrors the agent's
HD Customer share to the Customer (`helpdesk/integrations/erpnext/doc_share.py`). A colleague
has also shared one invoice of that customer with the agent. Frappe 16 opens a shared record even
without a role permission (`frappe/permissions.py`, `false_if_not_shared`). The stand-in permission
check below follows that rule and its `ignore_share_permissions` flag.

The tests enter through the product paths: `platform_core.api.support_agent.get_agent_ticket` and
the accounting actions that `erpnext_bridge/hooks.py` registers. No live service is called.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p387 -v)
"""

from __future__ import annotations

import copy
import importlib
import sys
import types
from pathlib import Path
from unittest.mock import patch

from platform_core.tests.test_cc_p384 import (
	ACCOUNTANT_ALPHA,
	COMPANY_ALPHA,
	CUSTOMER_ALPHA,
	SALES_INVOICE_ALPHA,
	SENSITIVE_AMOUNTS,
	AccountingTrialCase,
	AccountingTrialSite,
	FakePermissionError,
	FakeValidationError,
)

API_FOLDER = Path(__file__).resolve().parents[1] / "api"
SITE_NAME = "cc-p387.example.test"
AGENT = "agent@cc-p387.example.test"
TICKET = "HD-P387-0001"
OTHER_TICKET = "HD-P387-0002"
# Frappe 16 `false_if_not_shared`: only these permission types can come from a share.
SHARE_RIGHTS = frozenset({"read", "write", "share", "submit", "email", "print"})
AMOUNT_KEYS = ("grand_total", "outstanding_amount", "invoiced_amount", "billing_this_year", "total_unpaid")


class SupportTrialSite(AccountingTrialSite):
	"""The `cc-p387` trial site: ERPNext with the Helpdesk integration turned on."""

	def __init__(self):
		super().__init__()
		self.name = SITE_NAME
		self.installed_apps = [*self.installed_apps, "telephony", "helpdesk"]
		self.tables["HD Customer"] = {
			CUSTOMER_ALPHA: {
				"doctype": "HD Customer",
				"name": CUSTOMER_ALPHA,
				"customer_name": CUSTOMER_ALPHA,
				"erpnext_customer": CUSTOMER_ALPHA,
			}
		}
		self.tables["HD Ticket"] = {
			TICKET: {
				"doctype": "HD Ticket",
				"name": TICKET,
				"subject": "Aralik faturasi hakkinda soru",
				"status": "Open",
				"priority": "Medium",
				"raised_by": "musteri@cc-p387.example.test",
				"customer": CUSTOMER_ALPHA,
				"description": "Fatura tutari 2500 TRY gorunuyor, dogru mu?",
			},
			OTHER_TICKET: {
				"doctype": "HD Ticket",
				"name": OTHER_TICKET,
				"subject": "Baska bir ekibin kaydi",
				"status": "Open",
				"priority": "Low",
				"raised_by": "baska@cc-p387.example.test",
				"customer": CUSTOMER_ALPHA,
			},
		}
		self.roles = {AGENT: ["Agent"], ACCOUNTANT_ALPHA: ["Accounts User"]}
		# The agent's own role permissions: Helpdesk tickets and the company, no invoice.
		self.permissions[AGENT] = {"HD Ticket": {"read", "write"}, "Company": {"read"}}
		self.allowed_companies[AGENT] = {COMPANY_ALPHA}
		self.readable_tickets = {AGENT: {TICKET}}
		self.shares = {
			# Helpdesk mirrors the agent's HD Customer share to the ERPNext Customer.
			(AGENT, "HD Customer", CUSTOMER_ALPHA),
			(AGENT, "Customer", CUSTOMER_ALPHA),
			# A colleague shared one invoice of the customer with the agent.
			(AGENT, "Sales Invoice", SALES_INVOICE_ALPHA),
		}

	def has_permission(
		self,
		doctype: str,
		ptype: str = "read",
		doc: object = None,
		user: str | None = None,
		throw: bool = False,
		ignore_share_permissions: bool = False,
	) -> bool:
		caller = user or self.user
		allowed = super().has_permission(doctype, ptype, doc=doc, user=caller)
		if allowed and doctype == "HD Ticket" and doc is not None:
			allowed = str(getattr(doc, "name", doc)) in self.readable_tickets.get(caller, set())
		if not allowed and not ignore_share_permissions and ptype in SHARE_RIGHTS:
			shared = {name for user_name, kind, name in self.shares if user_name == caller and kind == doctype}
			if doc is None:
				allowed = bool(shared)
			else:
				allowed = str(doc if isinstance(doc, str) else doc.get("name")) in shared
		if not allowed and throw:
			raise FakePermissionError(f"{caller} lacks {ptype} permission on {doctype}")
		return allowed

	def runtime_modules(self):
		modules = super().runtime_modules()
		modules["frappe"].get_roles = lambda user=None: list(self.roles.get(user or self.user, []))
		return modules


class SupportAgentTrialCase(AccountingTrialCase):
	"""Calls the agent ticket endpoint of `platform_core` on the trial site."""

	def open_ticket(self, site: SupportTrialSite, ticket: str) -> dict:
		modules = site.runtime_modules()
		# `platform_core/api/__init__.py` imports the sign-in endpoints. A bare package over the same
		# folder loads only the real `support_agent.py` file.
		api_package = types.ModuleType("platform_core.api")
		api_package.__path__ = [str(API_FOLDER)]
		modules["platform_core.api"] = api_package
		modules.pop("platform_core.api.support_agent", None)
		with patch.dict(sys.modules, modules):
			view_module = importlib.reload(importlib.import_module("platform_core.support_agent_view"))
			api_module = importlib.import_module("platform_core.api.support_agent")
			self.assertIs(api_module.support_agent_view, view_module)
			return api_module.get_agent_ticket(ticket=ticket)

	def assert_refused_without_amount(self, site: SupportTrialSite, call) -> None:
		before = copy.deepcopy(site.tables)
		with self.assertRaises(FakePermissionError) as refusal:
			call()
		self.assertEqual(refusal.exception.http_status_code, 403)
		for amount in SENSITIVE_AMOUNTS:
			self.assertNotIn(amount, str(refusal.exception))
		self.assertEqual(site.tables, before)


class TestCcP387SupportAgentInvoiceAmounts(SupportAgentTrialCase):
	"""Verify CC-P387-A and CC-P387-B from the product entry points."""

	def test_cc_p387_a_agent_sees_the_customer_name_but_no_invoice_amount(self):
		site = SupportTrialSite()
		site.user = AGENT

		shown = self.open_ticket(site, TICKET)

		self.assertEqual(shown["name"], TICKET)
		self.assertEqual(shown["subject"], "Aralik faturasi hakkinda soru")
		self.assertEqual(shown["customer"], CUSTOMER_ALPHA)
		self.assertEqual(shown["customer_name"], CUSTOMER_ALPHA)
		# Only the listed ticket fields leave the server. The free text and every amount stay out.
		self.assertEqual(
			set(shown), {"name", "subject", "status", "priority", "raised_by", "customer", "customer_name"}
		)
		for amount_key in AMOUNT_KEYS:
			self.assertNotIn(amount_key, str(shown))
		for amount in SENSITIVE_AMOUNTS:
			self.assertNotIn(amount, str(shown))
		self.assertEqual(site.response_headers.get("Cache-Control"), "private, no-store")

		# A ticket the agent cannot read is refused like a missing one.
		self.assert_refused_without_amount(site, lambda: self.open_ticket(site, OTHER_TICKET))
		self.assert_refused_without_amount(site, lambda: self.open_ticket(site, "HD-P387-9999"))

		# A signed-in user without a support role gets no agent view.
		site.user = ACCOUNTANT_ALPHA
		site.permissions[ACCOUNTANT_ALPHA]["HD Ticket"] = {"read"}
		site.readable_tickets[ACCOUNTANT_ALPHA] = {TICKET}
		self.assert_refused_without_amount(site, lambda: self.open_ticket(site, TICKET))

		# A site without Helpdesk answers with a clear 503 error.
		site.user = AGENT
		site.installed_apps = [app for app in site.installed_apps if app != "helpdesk"]
		with self.assertRaises(FakeValidationError) as unavailable:
			self.open_ticket(site, TICKET)
		self.assertEqual(unavailable.exception.http_status_code, 503)

	def test_cc_p387_b_agent_asking_the_amount_directly_is_refused(self):
		site = SupportTrialSite()
		site.user = AGENT
		# Frappe opens the shared invoice record, but the agent has no invoice role permission.
		self.assertTrue(site.has_permission("Sales Invoice", "read", doc=SALES_INVOICE_ALPHA))
		self.assertFalse(site.has_permission("Sales Invoice", "read", ignore_share_permissions=True))

		for action, params in (
			("list_invoices", {"company": COMPANY_ALPHA, "party_kind": "customer", "party": CUSTOMER_ALPHA}),
			("list_invoices", {"company": COMPANY_ALPHA, "party_kind": "customer"}),
			(
				"get_party_account_summary",
				{"company": COMPANY_ALPHA, "party_kind": "customer", "party": CUSTOMER_ALPHA},
			),
		):
			with self.subTest(action=action, params=params):
				self.assert_refused_without_amount(site, lambda: self.call_bridge(site, action, **params))
		self.assertEqual(site.report_calls, [])

		# The accounting roles keep their access: the accountant still reads the same amount.
		site.user = ACCOUNTANT_ALPHA
		listed = self.call_bridge(
			site, "list_invoices", company=COMPANY_ALPHA, party_kind="customer", party=CUSTOMER_ALPHA,
			from_date="2026-12-01", to_date="2026-12-31",
		)
		self.assertEqual(
			[(row["name"], row["grand_total"]) for row in listed["invoices"]], [(SALES_INVOICE_ALPHA, "2500.00")]
		)


if __name__ == "__main__":
	unittest.main()
