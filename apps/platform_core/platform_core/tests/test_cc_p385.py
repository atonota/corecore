# SPDX-License-Identifier: MIT
"""CC-P385 acceptance tests: the support endpoints run on the separate Helpdesk app.

Each test opens an isolated "cc-p385" trial site with fictional customers. The production
`FrappeHelpdeskTicketGateway` writes to a stand-in of Helpdesk v16.4.0 (`HD Ticket` and the
`Communication` records its `reply_via_agent` and `create_communication_via_contact` methods write):

- CC-P385-A: A customer opens a ticket and the support team replies. The ticket is in Helpdesk and
  the customer reads the team reply through `get_ticket`.
- CC-P385-B: Helpdesk is not installed. The site still opens and the support endpoints return a
  clear "Helpdesk is not installed" error with HTTP 503.
"""

from __future__ import annotations

import ast
import unittest
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from platform_core.tests import test_cc_p234 as support_harness
from platform_core.tests.test_cc_p315 import open_cc_p315_trial

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
CUSTOMER = "ayse@cc-p315.example.test"
AGENT = "agent@cc-p385.example.test"


class HelpdeskTicketStandIn(SimpleNamespace):
	"""`HD Ticket` document with the two reply methods of Helpdesk v16.4.0."""

	def check_permission(self, _permission_type: str = "read") -> None:
		return None

	def insert(self):
		self._helpdesk.sequence += 1
		self.name = f"HD-P385-{self._helpdesk.sequence:04d}"
		self.modified = "2026-12-28 08:00:00.000000"
		self._helpdesk.tickets[self.name] = self
		return self

	def create_communication_via_contact(self, message: str):
		return self._helpdesk.add_communication(self.name, message, "Received", self.raised_by)

	def reply_via_agent(self, message: str):
		return self._helpdesk.add_communication(self.name, message, "Sent", AGENT)


class HelpdeskStandIn:
	"""Records of a site where Helpdesk v16.4.0 is installed."""

	def __init__(self) -> None:
		self.tickets: dict[str, HelpdeskTicketStandIn] = {}
		self.communications: list[dict[str, str]] = []
		self.sequence = 0

	def add_communication(self, ticket: str, content: str, direction: str, sender: str, kind="Communication"):
		row = {
			"name": f"COMM-{len(self.communications) + 1:04d}",
			"reference_doctype": "HD Ticket",
			"reference_name": ticket,
			"communication_type": kind,
			"sent_or_received": direction,
			"sender": sender,
			"content": content,
			"creation": f"2026-12-28 08:{len(self.communications):02d}:00.000000",
		}
		self.communications.append(row)
		return SimpleNamespace(name=row["name"])

	def get_doc(self, doctype_or_values, name: str | None = None):
		if isinstance(doctype_or_values, dict):
			values = {key: raw for key, raw in doctype_or_values.items() if key != "doctype"}
			return HelpdeskTicketStandIn(_helpdesk=self, **values)
		return self.tickets[name]

	def get_all(self, doctype: str, filters=None, fields=None, order_by=None, **_unused):
		if doctype != "Communication":
			return []
		rows = [row for row in self.communications if all(row.get(key) == want for key, want in filters.items())]
		rows.sort(key=lambda row: row["creation"], reverse=str(order_by or "").endswith("desc"))
		return [support_harness.sys.modules["frappe"]._dict({key: row[key] for key in fields}) for row in rows]


@contextmanager
def open_cc_p385_trial(*, helpdesk_installed: bool = True):
	"""Open the isolated `cc-p385` trial site wired to the production Helpdesk gateway."""
	with open_cc_p315_trial(site_name="cc-p385.example.test") as trial, ExitStack() as stack:
		frappe_runtime = trial.frappe_runtime
		helpdesk = HelpdeskStandIn()
		customer_support = trial.customer_support_mod
		apps = ["frappe", "erpnext", "tr_localization", "platform_core"]
		if helpdesk_installed:
			apps += ["telephony", "helpdesk"]

		def exists(doctype: str, filters: object = None):
			if doctype == "DocType":
				return filters in ("File", "User") or (helpdesk_installed and filters == "HD Ticket")
			return doctype == "HD Ticket" and filters in helpdesk.tickets

		def has_permission(doctype: str, ptype: str = "read", doc: object = None, user: str | None = None):
			if doctype != "HD Ticket" or not helpdesk_installed:
				return False
			if ptype == "create":
				return True
			ticket = helpdesk.tickets.get(str(getattr(doc, "name", doc)))
			return ticket is not None and ticket.raised_by == (user or frappe_runtime.local.session.user)

		stack.enter_context(patch.object(frappe_runtime, "get_installed_apps", lambda: list(apps), create=True))
		stack.enter_context(patch.object(frappe_runtime.db, "exists", exists))
		stack.enter_context(patch.object(frappe_runtime, "has_permission", has_permission, create=True))
		stack.enter_context(patch.object(frappe_runtime, "get_doc", helpdesk.get_doc, create=True))
		stack.enter_context(patch.object(frappe_runtime, "get_all", helpdesk.get_all, create=True))
		scope_gateway = customer_support.FrappeSupportScopeGateway()
		gateway = customer_support.FrappeHelpdeskTicketGateway()
		service = customer_support.CustomerSupportService(
			scope_gateway=scope_gateway,
			helpdesk_gateway=gateway,
			upload_service=support_harness.access_files.ResumableUploadService(
				access_gateway=customer_support.SupportUploadAccessGateway(
					scope_gateway=scope_gateway, helpdesk_gateway=gateway
				),
				chunk_store=support_harness.access_files.SiteDirectoryChunkStore(
					directory_resolver=lambda: trial.site_dir / "chunks"
				),
				file_writer=support_harness.access_files.FrappeAssembledFileWriter(),
			),
			idempotency_service=support_harness.write_guard.WriteIdempotencyService(
				store=support_harness.write_guard.InMemoryWriteIdempotencyStore(), clock=trial.clock
			),
			locale_reader=customer_support.FrappeCustomerLocaleReader(),
			queue_router=customer_support.SupportQueueRouter(
				config_source=customer_support.FileSupportQueueConfigLoader(
					config_path=lambda: trial.queue_config_file
				),
				language_directory=customer_support.ContractOpenLanguageDirectory(),
			),
			clock=trial.clock,
		)
		stack.enter_context(patch.object(trial.support_api, "customer_support_service", lambda: service))
		trial.helpdesk_records = helpdesk
		yield trial


class TestCcP385HelpdeskTrial(unittest.TestCase):
	"""Verify CC-P385-A and CC-P385-B from the support endpoints."""

	def open_ticket(self, trial) -> dict[str, object]:
		body = {"subject": "Fatura PDF acilmiyor", "description": "Aralik faturasi bos sayfa gosteriyor."}
		trial.switch_request(
			user=CUSTOMER,
			moment=datetime(2026, 12, 28, 8, 30, tzinfo=UTC),
			idempotency_key=str(uuid4()),
			payload=body,
		)
		return trial.support_api.create_ticket(**body)

	def test_cc_p385_a_customer_sees_the_team_reply_of_the_helpdesk_ticket(self):
		with open_cc_p385_trial() as trial:
			created = self.open_ticket(trial)

			# The ticket is a real `HD Ticket` record of Helpdesk, scoped to the tenant company and site.
			ticket = trial.helpdesk_records.tickets[created["name"]]
			self.assertEqual(ticket.raised_by, CUSTOMER)
			self.assertEqual(ticket.custom_platform_company, trial.company_id)
			self.assertEqual(ticket.custom_platform_site, "cc-p385.example.test")

			# The team answers in Helpdesk. An internal comment stays inside Helpdesk.
			ticket.reply_via_agent("<p>PDF yeniden olusturuldu. Lutfen tekrar deneyin.</p>")
			trial.helpdesk_records.add_communication(ticket.name, "Internal note", "Sent", AGENT, kind="Comment")

			trial.switch_request(user=CUSTOMER, payload={"ticket": created["name"]})
			shown = trial.support_api.get_ticket(ticket=created["name"])

			self.assertEqual(shown["name"], created["name"])
			self.assertEqual(shown["subject"], "Fatura PDF acilmiyor")
			self.assertEqual(
				[(message["author_role"], message["content"]) for message in shown["messages"]],
				[("team", "<p>PDF yeniden olusturuldu. Lutfen tekrar deneyin.</p>")],
			)
			self.assertNotIn("sender", shown["messages"][0])
			self.assertEqual(trial.response_headers.get("Cache-Control"), "private, no-store")

			# The customer's own reply is listed after the team reply, in time order.
			trial.switch_request(user=CUSTOMER, idempotency_key=str(uuid4()), payload={})
			trial.support_api.add_reply(ticket=created["name"], message="Tesekkurler, simdi aciliyor.")
			shown = trial.support_api.get_ticket(ticket=created["name"])
			self.assertEqual([message["author_role"] for message in shown["messages"]], ["team", "customer"])

			# Another customer of the same company cannot read the ticket.
			trial.switch_request(user="alex@cc-p315.example.test", payload={})
			with self.assertRaises(support_harness.sys.modules["frappe"].PermissionError):
				trial.support_api.get_ticket(ticket=created["name"])

	def test_cc_p385_b_site_without_helpdesk_returns_a_clear_support_error(self):
		hooks = ast.parse((PACKAGE_ROOT / "hooks.py").read_text(encoding="utf-8"))
		assigned = {
			target.id
			for node in hooks.body
			if isinstance(node, ast.Assign)
			for target in node.targets
			if isinstance(target, ast.Name)
		}
		# The core app does not require Helpdesk, so a site without it installs and opens.
		self.assertNotIn("required_apps", assigned)
		with open_cc_p385_trial(helpdesk_installed=False) as trial:
			unavailable = trial.customer_support_mod.SupportUnavailableError
			self.assertEqual(unavailable.http_status_code, 503)
			trial.switch_request(user=CUSTOMER, idempotency_key=str(uuid4()), payload={})
			for call in (
				lambda: trial.support_api.create_ticket(subject="Soru", description="Destek istiyorum."),
				lambda: trial.support_api.get_ticket(ticket="HD-P385-0001"),
				lambda: trial.support_api.add_reply(ticket="HD-P385-0001", message="Merhaba"),
			):
				with self.subTest(call=call), self.assertRaises(unavailable) as raised:
					call()
				self.assertIn("Helpdesk is not installed on this site", str(raised.exception))
			self.assertEqual(trial.helpdesk_records.tickets, {})


if __name__ == "__main__":
	unittest.main()
