# SPDX-License-Identifier: MIT
"""CC-P233 acceptance tests: a customer opens a support ticket and lists the company's tickets.

Each test opens an isolated "cc-p233" trial site with fictional customers. The production
`FrappeHelpdeskTicketGateway` writes to the in-memory Helpdesk stand-in of CC-P385, extended with
the `frappe.get_list` read that Helpdesk serves for `HD Ticket`:

- CC-P233-A: A customer opens a ticket. The fake Helpdesk receives one ticket carrying the company,
  site, user and platform app version, and `list_tickets` returns it.
- CC-P233-B: Two requests with the same Idempotency-Key open only one ticket.
- CC-P233-C: A user of another company asks for the list. No ticket of this company is returned.
"""

from __future__ import annotations

import unittest
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch
from uuid import uuid4

import platform_core
from platform_core.tests import test_cc_p234 as support_harness
from platform_core.tests.test_cc_p385 import HelpdeskTicketStandIn, open_cc_p385_trial

REPO_ROOT = Path(__file__).resolve().parents[4]
SITE = "cc-p233.example.test"
CUSTOMER = "ayse@cc-p315.example.test"
COLLEAGUE = "hans@cc-p315.example.test"
OUTSIDER = "deniz@cc-p233-other.example.test"
OTHER_COMPANY = "org-cc-p233-other"


@contextmanager
def open_cc_p233_trial():
	"""Open the `cc-p233` trial site; `get_list` reads tickets the caller may read, like Helpdesk."""
	with (
		patch(
			"platform_core.tests.test_cc_p385.open_cc_p315_trial",
			_site_named(SITE),
		),
		open_cc_p385_trial() as trial,
	):
		helpdesk = trial.helpdesk_records
		frappe_runtime = trial.frappe_runtime
		trial.list_calls = []

		def get_list(
			doctype, *, filters=None, fields=None, order_by=None, start=0, page_length=20, **_unused
		):
			trial.list_calls.append({"doctype": doctype, "filters": dict(filters or {})})
			if doctype != "HD Ticket":
				return []
			user = frappe_runtime.local.session.user
			rows = [
				ticket
				for ticket in reversed(list(helpdesk.tickets.values()))
				# Helpdesk lets a customer read the tickets the customer raised.
				if ticket.raised_by == user
				and all(getattr(ticket, key, None) == want for key, want in (filters or {}).items())
			]
			return [
				frappe_runtime._dict({field: getattr(ticket, field, None) for field in fields})
				for ticket in rows[start : start + page_length]
			]

		record_permission = frappe_runtime.has_permission

		def has_permission(doctype: str, ptype: str = "read", doc: object = None, user: str | None = None):
			# The customer role reads the `HD Ticket` type; Helpdesk then filters rows per record.
			if doctype == "HD Ticket" and ptype == "read" and doc is None:
				return True
			return record_permission(doctype, ptype, doc=doc, user=user)

		with (
			patch.object(frappe_runtime, "get_list", get_list, create=True),
			patch.object(frappe_runtime, "has_permission", has_permission, create=True),
		):
			yield trial


def _site_named(site_name: str):
	from platform_core.tests import test_cc_p315

	original = test_cc_p315.open_cc_p315_trial

	def opener(**kwargs):
		return original(**{**kwargs, "site_name": site_name})

	return opener


class TestCcP233SupportTickets(unittest.TestCase):
	"""Verify CC-P233-A, CC-P233-B and CC-P233-C from the support endpoints."""

	body: ClassVar[dict[str, str]] = {
		"subject": "Fatura PDF acilmiyor",
		"description": "Aralik faturasi bos sayfa gosteriyor.",
	}

	def open_ticket(self, trial, *, user: str = CUSTOMER, key: str | None = None) -> dict[str, object]:
		trial.switch_request(
			user=user,
			moment=datetime(2026, 12, 29, 8, 30, tzinfo=UTC),
			idempotency_key=key or str(uuid4()),
			payload=self.body,
		)
		return trial.support_api.create_ticket(**self.body)

	def list_as(self, trial, user: str, **query) -> dict[str, object]:
		trial.switch_request(user=user, payload=query)
		return trial.support_api.list_tickets(**query)

	def test_cc_p233_a_customer_opens_a_ticket_with_company_site_user_and_version(self):
		with open_cc_p233_trial() as trial:
			created = self.open_ticket(trial)

			(ticket,) = trial.helpdesk_records.tickets.values()
			self.assertEqual(ticket.name, created["name"])
			self.assertEqual(ticket.custom_platform_company, trial.company_id)
			self.assertEqual(ticket.custom_platform_site, SITE)
			self.assertEqual(ticket.raised_by, CUSTOMER)
			self.assertEqual(ticket.custom_platform_version, platform_core.__version__)
			self.assertEqual(created["app_version"], platform_core.__version__)

			listed = self.list_as(trial, CUSTOMER)
			self.assertEqual([row["name"] for row in listed["tickets"]], [created["name"]])
			summary = listed["tickets"][0]
			self.assertEqual(summary["subject"], self.body["subject"])
			self.assertEqual(summary["company"], trial.company_id)
			self.assertEqual(summary["site"], SITE)
			self.assertEqual(summary["raised_by"], CUSTOMER)
			self.assertEqual(summary["app_version"], platform_core.__version__)
			self.assertNotIn("description", summary)
			self.assertFalse(listed["has_more"])
			self.assertEqual(trial.response_headers.get("Cache-Control"), "private, no-store")
			# The list query itself is scoped to the company and site of the request.
			self.assertEqual(
				trial.list_calls[-1]["filters"],
				{"custom_platform_company": trial.company_id, "custom_platform_site": SITE},
			)

	def test_cc_p233_a_list_pages_and_rejects_bad_paging(self):
		with open_cc_p233_trial() as trial:
			names = [self.open_ticket(trial)["name"] for ticket_number in range(3)]
			first_page = self.list_as(trial, CUSTOMER, start=0, page_length=2)
			self.assertEqual([row["name"] for row in first_page["tickets"]], names[::-1][:2])
			self.assertTrue(first_page["has_more"])
			second_page = self.list_as(trial, CUSTOMER, start="2", page_length="2")
			self.assertEqual([row["name"] for row in second_page["tickets"]], [names[0]])
			self.assertFalse(second_page["has_more"])
			validation_error = trial.frappe_runtime.ValidationError
			for query in ({"start": -1}, {"page_length": 0}, {"page_length": 51}, {"start": "x"}):
				with self.subTest(query=query), self.assertRaises(validation_error):
					self.list_as(trial, CUSTOMER, **query)

	def test_cc_p233_b_same_key_opens_one_ticket(self):
		with open_cc_p233_trial() as trial:
			key = str(uuid4())
			first = self.open_ticket(trial, key=key)
			second = self.open_ticket(trial, key=key)
			self.assertEqual(second, first)
			self.assertEqual(len(trial.helpdesk_records.tickets), 1)
			self.assertEqual(len(self.list_as(trial, CUSTOMER)["tickets"]), 1)

	def test_cc_p233_b_create_without_key_is_rejected(self):
		with open_cc_p233_trial() as trial:
			trial.switch_request(user=CUSTOMER, payload=self.body)
			with self.assertRaises(support_harness.write_guard.IdempotencyKeyMissingError):
				trial.support_api.create_ticket(**self.body)
			self.assertEqual(trial.helpdesk_records.tickets, {})

	def test_cc_p233_c_other_company_user_gets_no_company_ticket(self):
		with open_cc_p233_trial() as trial:
			permission_error = trial.frappe_runtime.PermissionError
			created = self.open_ticket(trial)

			# A signed-in user of another company is not a member of this site's company.
			with self.assertRaises(permission_error):
				self.list_as(trial, OUTSIDER)

			# A Helpdesk row of another company on the same Helpdesk store never reaches the list.
			foreign = HelpdeskTicketStandIn(
				_helpdesk=trial.helpdesk_records,
				subject="Other company",
				description="Not yours.",
				status="Open",
				raised_by=CUSTOMER,
				custom_platform_company=OTHER_COMPANY,
				custom_platform_site="cc-p233-other.example.test",
			).insert()
			listed = self.list_as(trial, CUSTOMER)
			self.assertEqual([row["name"] for row in listed["tickets"]], [created["name"]])
			self.assertNotIn(foreign.name, str(listed))

			# The same tickets are not returned once the site belongs to another company.
			with (
				patch.object(
					trial.customer_support_mod.site_membership, "site_organization", lambda: OTHER_COMPANY
				),
				patch.object(
					trial.customer_support_mod.site_membership,
					"active_membership",
					lambda account, organization: organization == OTHER_COMPANY,
				),
			):
				other = self.list_as(trial, CUSTOMER)
			self.assertEqual(other["tickets"], [])

	def test_cc_p233_c_list_requires_ticket_read_permission(self):
		with open_cc_p233_trial() as trial:
			permission_error = trial.frappe_runtime.PermissionError
			self.open_ticket(trial)
			with patch.object(trial.frappe_runtime, "has_permission", lambda *args, **kwargs: False):
				with self.assertRaises(permission_error):
					self.list_as(trial, CUSTOMER)

	def test_cc_p233_contract_lists_both_operations_as_available(self):
		idempotency = (REPO_ROOT / "contracts" / "idempotency.md").read_text(encoding="utf-8")
		for operation in ("create_ticket", "list_tickets"):
			rows = [
				line for line in idempotency.splitlines() if f"platform_core.api.support.{operation}`" in line
			]
			with self.subTest(operation=operation):
				self.assertEqual(len(rows), 1)
				self.assertTrue(rows[0].rstrip().endswith("| var |"))
		openapi = (REPO_ROOT / "contracts" / "platform_core-support.openapi.yaml").read_text(encoding="utf-8")
		self.assertTrue("/api/method/platform_core.api.support.list_tickets:" in openapi)


if __name__ == "__main__":
	unittest.main()
