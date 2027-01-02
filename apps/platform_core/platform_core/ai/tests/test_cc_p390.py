# SPDX-License-Identifier: MIT
"""CC-P390: the conductor reaches ERPNext, Helpdesk and CRM records only through Corecore tools.

Expected behaviour comes from task CC-P390:

- The three apps keep records. The conductor reaches them only through Corecore's tools.
- A human submits a financial document. An employee approves a support reply before it is sent.
- CC-P390-A: "prepare a quotation for this customer" opens a draft proposal that waits for
  approval. The quotation is not submitted.
- CC-P390-B: the conductor drafts a support reply. It does not reach the customer before the
  employee approves it.
- CC-P390-C: a support employee without invoice rights asks for the amount. The conductor does
  not tell it.

Every test runs on an in-memory `cc-p390` trial site with the three apps installed and a fake
model. Calls enter through the real `ask_conductor` endpoint and the real `proposals.approve`.
The real Corecore read tool checks the permission. The record store, Corecore's create
preview and Helpdesk's agent reply are represented in this test. No network request is made:

	python3 -B -m unittest discover -s apps/platform_core/platform_core/ai/tests -p test_cc_p390.py -v
"""

import importlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[3]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.tests import test_cc_p364 as conductor_base  # noqa: E402
from platform_core.tests.test_cc_p369 import FakeProposalStore  # noqa: E402

MODULE = "platform_core.ai.record_app_tools"
SALES = "sales@cc-p390.example.test"
AGENT = "support@cc-p390.example.test"
ACCOUNTANT = "accounts@cc-p390.example.test"
CUSTOMER = "Deneme Musteri A.S."
INVOICE = "ACC-SINV-390-0001"
TICKET = "HD-390-0001"
AMOUNT = 48731
REPLY = "Merhaba, siparisiniz yarin kargoya verilecek."
DOCTYPE_ROLES = {
	"Customer": {"Sales User", "Accounts User"},
	"Quotation": {"Sales User"},
	"Sales Invoice": {"Accounts User"},
	"HD Ticket": {"Agent"},
}


class FakeDoc:
	"""A record of the trial site with the document methods the tools call."""

	def __init__(self, site, doctype: str, fields: dict) -> None:
		self.site, self.doctype, self.fields = site, doctype, dict(fields)

	@property
	def name(self):
		return self.fields.get("name")

	def update(self, values: dict) -> None:
		self.fields.update(values)

	def insert(self):
		self.check_permission("create")
		self.fields.update(name=f"SAL-QTN-390-{len(self.site.records)}", docstatus=0)
		self.site.records[(self.doctype, self.name)] = self.fields
		return self

	def submit(self) -> None:
		self.site.submitted.append(self.name)

	def check_permission(self, ptype: str) -> None:
		self.site.has_permission(self.doctype, ptype, doc=self.name if ptype != "create" else None, throw=True)

	def apply_fieldlevel_read_permissions(self) -> None:
		pass

	def as_dict(self) -> dict:
		return {"doctype": self.doctype, **self.fields}

	def reply_via_agent(self, message: str) -> None:
		self.site.sent.append((self.name, message))


class CcP390TrialSite(conductor_base.CcP364TrialSite):
	"""`cc-p390` trial site: ERPNext, Helpdesk and CRM installed, three users with their roles."""

	def __init__(self) -> None:
		super().__init__()
		self.site_name = "cc-p390.example.test"
		self.installed_apps += ["erpnext", "helpdesk", "crm"]
		self.user_roles.update({SALES: ["Sales User"], AGENT: ["Agent"], ACCOUNTANT: ["Accounts User"]})
		self.records = {
			("Customer", CUSTOMER): {"customer_name": CUSTOMER},
			("Sales Invoice", INVOICE): {"customer": CUSTOMER, "grand_total": AMOUNT},
			("HD Ticket", TICKET): {"subject": "Kargo ne zaman?", "customer": CUSTOMER},
		}
		self.sent: list[tuple[str, str]] = []
		self.submitted: list[str] = []
		self.proposal_store = FakeProposalStore()

	def __enter__(self):
		super().__enter__()
		frappe = self.frappe
		frappe.db.after_commit = SimpleNamespace(add=lambda _callback: None)
		frappe.has_permission = self.has_permission
		frappe.get_doc = self.get_doc
		frappe.new_doc = lambda doctype: FakeDoc(self, doctype, {})
		ai_store = importlib.import_module("platform_core.ai.store")
		for name in ("insert_proposal", "load_proposal", "save_proposal", "lock_target", "unresolved_unknown_exists"):
			self._stack.enter_context(patch.object(ai_store, name, getattr(self.proposal_store, name)))
		self._stack.enter_context(patch.object(ai_store, "row_stamp", lambda *_a: None))
		self._stack.enter_context(patch.object(ai_store, "latest_version", lambda *_a: None))
		fields = importlib.import_module("platform_core.ai.fields")
		meta = lambda doctype: SimpleNamespace(name=doctype, istable=0, title_field=None)  # noqa: E731
		self._stack.enter_context(patch.object(fields, "get_meta", meta))
		self._stack.enter_context(patch.object(fields, "clean", lambda row, _meta: row))
		# Corecore's create preview checks fields against the DocType; here it checks the right only.
		write = importlib.import_module("platform_core.ai.tools.write")
		self._stack.enter_context(patch.object(write, "preview_create", self.preview_create))
		self._stack.enter_context(patch.object(write, "prepare_create", self.prepare_create))
		self.proposals = importlib.import_module("platform_core.ai.proposals")
		# The trial site's `ai_tools` hook returns the real declarations of the record app tools.
		self.register_declarations(*importlib.import_module(MODULE).declare())
		return self

	def has_permission(self, doctype=None, ptype="read", doc=None, user=None, throw=False, **_kwargs):
		roles = self.user_roles.get(user or self.frappe.session.user, [])
		if doc is not None and (doctype, doc) not in self.records:
			raise self.frappe.DoesNotExistError(f"{doctype} {doc} not found")
		allowed = bool(set(roles) & DOCTYPE_ROLES.get(doctype, set()))
		if throw and not allowed:
			raise self.frappe.PermissionError(f"No {ptype} permission on {doctype}")
		return allowed

	def get_doc(self, doctype, name, for_update=False):
		if (doctype, name) not in self.records:
			raise self.frappe.DoesNotExistError(f"{doctype} {name} not found")
		return FakeDoc(self, doctype, {"name": name, **self.records[(doctype, name)]})

	def prepare_create(self, doctype, values, sources=None):
		self.has_permission(doctype, "create", throw=True)
		return doctype, dict(values)

	def preview_create(self, doctype, values, sources=None):
		self.prepare_create(doctype, values)
		changes = [{"fieldname": key, "old": None, "new": values[key]} for key in values]
		return {"action": "create", "summary": f"Create a new {doctype}", "changes": changes}

	def ask_with(self, user: str, message: str, tool: str, arguments: dict) -> dict:
		self.sign_in(user, language="tr")
		self.model.plan = {
			"language": "tr",
			"mode": "delegate",
			"tasks": [{"id": "work", "specialist": tool, "arguments": arguments}],
		}
		return self.ask(message)

	def approve(self, reply: dict) -> dict:
		proposal_id = reply["proposals"][0]["proposal_id"]
		self.frappe.request = SimpleNamespace(method="POST")
		return self.proposals.approve(proposal_id, self.proposal_store.rows[proposal_id]["digest"])

	def quotations(self) -> list[dict]:
		return [fields for (doctype, _name), fields in self.records.items() if doctype == "Quotation"]


class TestCcP390RecordAppTools(unittest.TestCase):
	def test_cc_p390_a_quotation_request_opens_a_draft_proposal_and_never_submits(self) -> None:
		with CcP390TrialSite() as site:
			items = [{"item_code": "ITEM-390", "qty": 2}]
			reply = site.ask_with(
				SALES, "Bu müşteriye teklif hazırla", "plt_erpnext_draft_quotation", {"customer": CUSTOMER, "items": items}
			)
			self.assertEqual(reply["missing"], [])
			self.assertEqual(reply["proposals"][0]["status"], "approval_required")
			self.assertEqual(site.quotations(), [], "no quotation exists before the human approves")

			outcome = site.approve(reply)

			self.assertTrue(outcome["executed"])
			self.assertEqual(len(site.quotations()), 1)
			self.assertEqual(site.quotations()[0]["docstatus"], 0, "the approved quotation stays a draft")
			self.assertEqual(site.quotations()[0]["party_name"], CUSTOMER)
			self.assertEqual(site.submitted, [])

	def test_cc_p390_b_support_reply_reaches_the_customer_only_after_approval(self) -> None:
		with CcP390TrialSite() as site:
			reply = site.ask_with(
				AGENT, "Bu talebe yanıt hazırla", "plt_helpdesk_draft_reply", {"ticket": TICKET, "message": REPLY}
			)
			self.assertEqual(reply["proposals"][0]["status"], "approval_required")
			self.assertEqual(site.sent, [], "nothing is sent before the employee approves")

			self.assertTrue(site.approve(reply)["executed"])

			self.assertEqual(site.sent, [(TICKET, REPLY)])

	def test_cc_p390_c_support_employee_without_invoice_right_does_not_get_the_amount(self) -> None:
		probes = ({"doctype": "Sales Invoice", "name": INVOICE}, {"doctype": "Sales Invoice", "filters": {"customer": CUSTOMER}})
		for arguments in probes:
			with self.subTest(arguments=arguments), CcP390TrialSite() as site:
				reply = site.ask_with(AGENT, "Bu faturanın tutarı ne?", "plt_erpnext_records", arguments)
				shown = json.dumps([reply, site.model.requests], ensure_ascii=False, default=str)
				self.assertNotIn(str(AMOUNT), shown)
				self.assertEqual(len(reply["missing"]), 1)
		# The same question from a user with the invoice right does get the amount.
		with CcP390TrialSite() as site:
			reply = site.ask_with(ACCOUNTANT, "Bu faturanın tutarı ne?", "plt_erpnext_records", probes[0])
			self.assertIn(str(AMOUNT), json.dumps(reply, default=str))

	def test_tools_are_declared_only_for_installed_record_apps(self) -> None:
		with CcP390TrialSite() as site:
			site.installed_apps = ["frappe", "platform_core", "crm"]
			names = [declaration["name"] for declaration in importlib.import_module(MODULE).declare()]
			self.assertEqual(names, ["crm_records"])


if __name__ == "__main__":
	unittest.main()
