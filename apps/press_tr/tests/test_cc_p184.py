# SPDX-License-Identifier: AGPL-3.0
"""CC-P184: a Press identity row carries the e-mail and the team memberships.

The test runs against the disposable Press test site (tests/run.sh). Teams are set up through the
real `ensure_team` and `close_organization` endpoints. identity-sync reads the real
`list_identities` endpoint with its own paging and row parser (`identity_sync.sites`). Then the
real comparison (`identity_sync.reconcile.find_differences`) runs against a fake Keycloak: a list
of invented Keycloak users. No real Keycloak is called. All data is invented.
"""

import json
import sys
import unittest
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

import frappe
import test_identity_http as base
from test_auth_http import PressHttpClient

# tests/run.sh copies identity-sync next to this file. A repository checkout has it here.
SOURCE = Path(__file__).resolve().parents[3] / "identity" / "identity_sync"
if SOURCE.is_dir() and str(SOURCE) not in sys.path:
	sys.path.insert(0, str(SOURCE))

from identity_sync.mapping import Organization, UserSnapshot  # noqa: E402
from identity_sync.reconcile import PRESS, Difference, find_differences  # noqa: E402
from identity_sync.sites import _all_identities  # noqa: E402

ISSUER = base.ISSUER


class CcP184Test(PressHttpClient, unittest.TestCase):
	token_issuer = ISSUER
	# The fake Keycloak issuer (JWKS and token endpoint) of the identity HTTP tests.
	setUpClass = classmethod(base.IdentityHttpTest.setUpClass.__func__)
	token = base.IdentityHttpTest.token
	call = base.IdentityHttpTest.call
	identity_inventory = base.IdentityHttpTest.identity_inventory

	def ensure_team(self, subject, email, organization_id):
		body = {
			"issuer": ISSUER,
			"subject": subject,
			"email": email,
			"email_verified": True,
			"organization_id": organization_id,
		}
		status, response = self.call("ensure_team", body, self.token())
		self.assertEqual(status, 200, response)

	def press_identities(self, subjects):
		"""identity-sync reads every page, then keeps the rows of this test."""
		token = self.token()

		def read_page(page):
			status, headers, payload = self.exchange(
				"GET",
				f"{base.IDENTITY_INVENTORY_ROUTE}?{urlencode(page)}",
				{"Authorization": f"Bearer {token}"},
			)
			self.assertEqual(status, 200, payload)
			return json.loads(payload)["message"]

		return [identity for identity in _all_identities(read_page) if identity.subject in subjects]

	def raw_row(self, subject):
		token = self.token()
		start = 0
		while True:
			status, response = self.identity_inventory({"start": start}, token)
			self.assertEqual(status, 200)
			page = response["message"]
			for row in page["identities"]:
				if row["subject"] == subject:
					return row
			self.assertTrue(page["has_next_page"], subject)
			start += len(page["identities"])

	def keycloak_user(self, subject, email, *organization_ids):
		return UserSnapshot(
			subject=subject,
			email=email,
			email_verified=True,
			enabled=True,
			first_name="Test",
			last_name="User",
			organizations=tuple(Organization(id=org, alias=f"alias-{org}") for org in organization_ids),
		)

	def test_cc_p184_a_email_mismatch(self):
		subject = f"cc-p184-a-{uuid4().hex}"
		press_email = f"{subject}@example.test"
		organization_id = f"org-a-{uuid4().hex}"
		self.ensure_team(subject, press_email, organization_id)

		row = self.raw_row(subject)
		self.assertEqual(set(row), {"issuer", "subject", "enabled", "email", "organization_ids"})
		self.assertEqual(row["email"], press_email)
		self.assertEqual(row["organization_ids"], [organization_id])

		keycloak = [self.keycloak_user(subject, f"new-{subject}@example.test", organization_id)]
		differences = find_differences(
			keycloak, self.press_identities({subject}), {}, issuer=ISSUER, tenants=()
		)
		self.assertEqual(differences, [Difference(PRESS, subject, "email_mismatch")])

		# The same e-mail, in another case, is no difference.
		keycloak = [self.keycloak_user(subject, press_email.upper(), organization_id)]
		differences = find_differences(
			keycloak, self.press_identities({subject}), {}, issuer=ISSUER, tenants=()
		)
		self.assertEqual(differences, [])

	def test_cc_p184_b_unexpected_team_membership(self):
		subject = f"cc-p184-b-{uuid4().hex}"
		email = f"{subject}@example.test"
		kept, extra, closed = (f"org-{name}-{uuid4().hex}" for name in ("kept", "extra", "closed"))
		for organization_id in (kept, extra, closed):
			self.ensure_team(subject, email, organization_id)
		# A closed organization keeps its members only as a record (CC-30).
		status, response = self.call(
			"close_organization", {"issuer": ISSUER, "organization_id": closed}, self.token()
		)
		self.assertEqual(status, 200, response)

		# A team without a Keycloak organization id is not listed.
		frappe.init("press.localhost")
		frappe.connect()
		try:
			from press_tr.press_identity.identity import create_team

			create_team(email, f"no-org-{uuid4().hex}")
			frappe.db.commit()
		finally:
			frappe.destroy()

		self.assertEqual(self.raw_row(subject)["organization_ids"], sorted([kept, extra]))

		keycloak = [self.keycloak_user(subject, email, kept)]
		differences = find_differences(
			keycloak, self.press_identities({subject}), {}, issuer=ISSUER, tenants=()
		)
		self.assertEqual(differences, [Difference(PRESS, subject, "unexpected_team_membership", extra)])

	def test_cc_p184_c_requires_service_token(self):
		self.assertEqual(self.identity_inventory({})[0], 403)
		self.assertEqual(self.identity_inventory({}, self.token(authorized_party="press"))[0], 403)
		self.assertEqual(self.identity_inventory({}, self.token(audience="other"))[0], 403)


if __name__ == "__main__":
	unittest.main()
