# SPDX-License-Identifier: AGPL-3.0
"""CW-P40: a team owner lists the pending and active support requests of the own teams."""

import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
	sys.path.insert(0, str(TESTS_DIR))

from iyzico_stubs import load_file
from panel_read_stubs import NOW, CustomerSession, PanelSite, load_endpoint
from test_cc_p202 import (
	CUSTOMER_USER,
	SUPPORT_OPERATOR,
	FakePermissionError,
	FakeValidationError,
)

SupportRequestAccessTests = load_file("press_tr/api/test_support_requests.py").SupportRequestAccessTests


class SupportRequestListCase(SupportRequestAccessTests, unittest.TestCase):
	def setUp(self):
		self.site = PanelSite()
		self.site.user = CUSTOMER_USER
		self.site.users[SUPPORT_OPERATOR]["full_name"] = "Sample Operator"
		self.site.doctype_permissions["Support Access"] = {"Press User": {"read", "write"}}
		self.customer = CustomerSession(self.site)
		self.framework, self.support = load_endpoint(
			self, self.site, "press_tr.api.support_requests", customer=self.customer
		)

	def sign_out(self):
		self.customer.signed_in = False

	def add_request(self, name, *, team="team-alpha", status="Pending", sites=("a.example.test",), **fields):
		self.site.add(
			"Support Access",
			name,
			**{
				"target_team": team,
				"status": status,
				"reason": "Investigate failed backup",
				"requested_by": SUPPORT_OPERATOR,
				"login_as_administrator": 0,
				"creation": "2026-12-27 11:00:00",
				**fields,
			},
		)
		for index, site in enumerate(sites):
			self.site.add(
				"Support Access Resource",
				f"{name}-{index}",
				parenttype="Support Access",
				parent=name,
				document_type="Site",
				document_name=site,
				idx=index,
			)

	def list_requests(self, **page):
		self.customer.form = dict(page)
		return self.support.list_open_requests(**page)

	def test_pending_and_active_requests_have_the_banner_fields(self):
		self.add_request("sup-pending")
		self.add_request(
			"sup-active",
			status="Accepted",
			creation="2026-12-27 10:00:00",
			login_as_administrator=1,
			custom_ptr_approved_at=NOW - timedelta(hours=1),
			access_allowed_till=NOW + timedelta(hours=2),
		)
		listed = self.list_requests()
		self.assertEqual(
			listed["requests"],
			[
				{
					"name": "sup-pending",
					"sites": ["a.example.test"],
					"operator_name": "Sample Operator",
					"administrator": False,
					"scope": "view",
					"reason": "Investigate failed backup",
					"status": "Pending",
					"requested_at": "2026-12-27T08:00:00Z",
					"approved_at": None,
					"expires_at": None,
				},
				{
					"name": "sup-active",
					"sites": ["a.example.test"],
					"operator_name": "Sample Operator",
					"administrator": True,
					"scope": None,
					"reason": "Investigate failed backup",
					"status": "Accepted",
					"requested_at": "2026-12-27T07:00:00Z",
					"approved_at": "2026-12-27T08:00:00Z",
					"expires_at": "2026-12-27T11:00:00Z",
				},
			],
		)
		self.assertEqual(
			self.customer.limits, [("press_tr.api.support_requests.list_open_requests", 120, 3600)]
		)

	def test_closed_and_expired_requests_are_not_listed(self):
		for status in ("Rejected", "Revoked", "Forfeited", "Expired"):
			self.add_request(f"sup-{status}", status=status, access_allowed_till=NOW + timedelta(hours=1))
		# The exact expiry moment is over, as in the consent policy.
		self.add_request("sup-over", status="Accepted", access_allowed_till=NOW)
		self.assertEqual(self.list_requests()["requests"], [])

	def test_a_team_member_who_is_not_the_owner_sees_nothing(self):
		self.add_request("sup-1")
		self.framework.session.user = "member@example.test"
		self.site.users["member@example.test"] = dict(self.site.users[CUSTOMER_USER])
		self.assertEqual(self.list_requests()["requests"], [])

	def test_the_operator_email_is_never_shown(self):
		self.add_request("sup-1")
		self.site.users[SUPPORT_OPERATOR]["full_name"] = SUPPORT_OPERATOR
		listed = self.list_requests()
		self.assertIsNone(listed["requests"][0]["operator_name"])
		self.assertNotIn("@", json.dumps(listed))

	def test_the_scope_field_is_used_when_the_site_has_it(self):
		self.add_request("sup-1", custom_ptr_support_scope="follow")
		self.assertEqual(self.list_requests()["requests"][0]["scope"], "view")
		self.site.meta_fields["Support Access"] = {"custom_ptr_support_scope"}
		self.assertEqual(self.list_requests()["requests"][0]["scope"], "follow")

	def test_the_page_is_bounded(self):
		for number in range(3):
			self.add_request(f"sup-{number}")
		first = self.list_requests(limit=2)
		self.assertEqual([row["name"] for row in first["requests"]], ["sup-0", "sup-1"])
		self.assertTrue(first["has_next_page"])
		second = self.list_requests(limit=2, start=2)
		self.assertEqual([row["name"] for row in second["requests"]], ["sup-2"])
		with self.assertRaises(FakeValidationError):
			self.list_requests(limit=51)

	def test_a_missing_document_permission_refuses_the_list(self):
		self.site.doctype_permissions["Support Access"] = {}
		with self.assertRaises(FakePermissionError):
			self.list_requests()


if __name__ == "__main__":
	unittest.main()
