# SPDX-License-Identifier: MIT
"""CC-22: the common sign-in checks the company membership before it opens a session.

Each company has its own Frappe site. The site setting `keycloak_organization_id` names the company of
the site. A `PLT Organization Membership` record holds a user's membership of one company.

The test identity has two membership records: company A is active, company B is ended.

- CC-22-A: the linked account signs in to the A site. The membership check passes and a session opens.
- CC-22-B: the same identity signs in to the B site. No session opens there.

With Frappe installed, both cases run through the real callback address, like the other sign-in tests.
Only the identity provider is a local sample: the product keeps its real provider. Without Frappe, a
small stand-in supplies the parts of Frappe that the membership check reads, and the records live in
memory. The sign-in must never create a membership.
"""

import importlib.util
import sys
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch


def _has_real_frappe() -> bool:
	module = sys.modules.get("frappe")
	if module is not None:
		return getattr(module, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()
MEMBERSHIP = "PLT Organization Membership"
FIRST_COMPANY = "test-cc22-org-a"
SECOND_COMPANY = "test-cc22-org-b"
MEMBER = "cc22.uye@example.test"
SUBJECT = "cc22-linked-sub"
PACKAGE = Path(__file__).resolve().parents[1]


class _Dict(dict):
	def __getattr__(self, name):
		return self.get(name)


class _Database:
	"""The part of `frappe.db` that the membership check reads, with the records in memory."""

	def __init__(self):
		self.rows = {}

	def exists(self, doctype, filters=None):
		if doctype != MEMBERSHIP:
			return None
		for name, row in self.rows.items():
			values = {"name": name, **row}
			if all(
				values.get(field) != wanted[1]
				if isinstance(wanted, tuple) and wanted[0] == "!="
				else values.get(field) == wanted
				for field, wanted in (filters or {}).items()
			):
				return name
		return None


if not REAL_FRAPPE and "frappe" not in sys.modules:
	_stand_in = types.ModuleType("frappe")
	_stand_in.conf = _Dict()
	_stand_in.db = _Database()
	_stand_in._dict = _Dict
	sys.modules["frappe"] = _stand_in

import frappe

from platform_core.identity import site_membership


class _Memberships:
	"""Writes the membership records of the test identity: A active, B ended."""

	def write(self) -> dict:
		if REAL_FRAPPE:
			from platform_core.identity import enterprise_membership

			frappe.db.delete(MEMBERSHIP, {"user": MEMBER})
			names = {}
			with enterprise_membership.identity_sync_write():
				for organization, status in ((FIRST_COMPANY, "active"), (SECOND_COMPANY, "ended")):
					names[organization] = (
						frappe.get_doc(
							{
								"doctype": MEMBERSHIP,
								"organization": organization,
								"user": MEMBER,
								"status": status,
							}
						)
						.insert()
						.name
					)
			return names
		self.database.rows = {
			"cc22-a": {"organization": FIRST_COMPANY, "user": MEMBER, "status": "active"},
			"cc22-b": {"organization": SECOND_COMPANY, "user": MEMBER, "status": "ended"},
		}
		return {FIRST_COMPANY: "cc22-a", SECOND_COMPANY: "cc22-b"}

	def records(self) -> list:
		if REAL_FRAPPE:
			return frappe.get_all(
				MEMBERSHIP,
				filters={"user": MEMBER},
				fields=["organization", "status"],
				order_by="organization asc",
			)
		return sorted(
			(
				{"organization": row["organization"], "status": row["status"]}
				for row in self.database.rows.values()
			),
			key=lambda row: row["organization"],
		)


EXPECTED_RECORDS = [
	{"organization": FIRST_COMPANY, "status": "active"},
	{"organization": SECOND_COMPANY, "status": "ended"},
]


class TestCC22MembershipCheck(unittest.TestCase):
	"""The decision of `site_membership.may_open_session`, which the sign-in callback calls."""

	def setUp(self):
		self.memberships = _Memberships()
		if REAL_FRAPPE:
			frappe.set_user("Administrator")
			from platform_core.identity.tests import helpers

			helpers.ensure_user(MEMBER)
			self.addCleanup(frappe.db.rollback)
		else:
			self.memberships.database = _Database()
			patcher = patch.object(frappe, "db", self.memberships.database, create=True)
			patcher.start()
			self.addCleanup(patcher.stop)
		self.memberships.write()
		self.organization = ""
		patcher = patch.object(site_membership, "site_organization", lambda: self.organization)
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_active_membership_of_site_company_may_open_session(self):
		self.organization = FIRST_COMPANY
		self.assertTrue(site_membership.may_open_session(MEMBER))
		self.assertEqual(self.memberships.records(), EXPECTED_RECORDS)

	def test_ended_membership_of_site_company_may_not_open_session(self):
		self.organization = SECOND_COMPANY
		self.assertFalse(site_membership.may_open_session(MEMBER))
		# Out of scope: the check never creates or reopens a membership.
		self.assertEqual(self.memberships.records(), EXPECTED_RECORDS)

	def test_company_without_any_record_may_not_open_session(self):
		self.organization = "test-cc22-org-c"
		self.assertFalse(site_membership.may_open_session(MEMBER))
		self.assertEqual(self.memberships.records(), EXPECTED_RECORDS)

	def test_guest_never_opens_session(self):
		self.organization = FIRST_COMPANY
		self.assertFalse(site_membership.may_open_session("Guest"))
		self.assertFalse(site_membership.may_open_session(""))

	def test_site_without_company_and_administrator_are_not_checked(self):
		self.assertTrue(site_membership.may_open_session(MEMBER))
		self.organization = SECOND_COMPANY
		self.assertTrue(site_membership.may_open_session("Administrator"))

	def test_callback_checks_membership_before_session_opens(self):
		source = (PACKAGE / "identity" / "sign_in.py").read_text(encoding="utf-8")
		check = source.index("if not site_membership.may_open_session(user):")
		self.assertLess(source.index("user = resolve_user(settings.issuer, claims)"), check)
		self.assertLess(check, source.index("frappe.local.login_manager.login_as(user)"))


@unittest.skipUnless(REAL_FRAPPE, "The real sign-in callback needs a Frappe site.")
class TestCC22SignInThroughCallback(unittest.TestCase):
	"""Both cases through the real callback address, with a local sample identity provider."""

	@classmethod
	def setUpClass(cls):
		from platform_core.identity import provider_setup
		from platform_core.identity.tests import helpers as h

		super().setUpClass()
		cls.h = h
		cls.settings = h.SiteSettings().__enter__()
		cls.addClassCleanup(cls.settings.__exit__, None, None, None)
		provider_setup.ensure_social_login_key()
		frappe.set_user("Administrator")
		h.ensure_user(MEMBER)
		h.refresh()

	def setUp(self):
		h = self.h
		frappe.set_user("Administrator")
		h.clear_links(MEMBER)
		self.addCleanup(self._clean)
		self.memberships = _Memberships()
		self.memberships.write()
		# The identity is already linked to the account (a "linked account").
		h.make_link(SUBJECT, MEMBER)
		h.refresh()
		self.client = h.new_client()

	def _clean(self):
		frappe.set_user("Administrator")
		frappe.db.delete(MEMBERSHIP, {"user": MEMBER})
		self.h.clear_links(MEMBER)

	def _provider(self):
		from platform_core.identity import identity_provider

		class LocalSampleProvider(identity_provider.IdentityProvider):
			"""Local stand-in for idpass or a compatible provider. It never calls the network."""

			def verify(self, code, attempt):
				if code != "cc22-code":
					raise identity_provider.IdentityNotVerifiedError(400, "Not verified.")
				return identity_provider.VerifiedIdentity(
					issuer=self.issuer,
					subject=SUBJECT,
					claims={
						"sub": SUBJECT,
						"email": MEMBER,
						"email_verified": True,
						"auth_time": int(time.time()),
					},
					tokens={},
				)

		provider = LocalSampleProvider()
		provider.issuer = self.h.ISSUER
		return provider

	def _sign_in_to(self, organization):
		h = self.h
		with h.SiteSettings({"keycloak_organization_id": organization}):
			started, query = h.start_login(self.client, "/panel")
			self.assertEqual(started.status_code, 200, started.data[:300])
			with patch("platform_core.identity.sign_in.identity_provider_for", return_value=self._provider()):
				response = h.request(
					self.client.get, h.CALLBACK, query_string={"code": "cc22-code", "state": query["state"]}
				)
			user = h.logged_user(self.client)
		h.refresh()
		return response, user

	def test_cc_22_a_linked_account_signs_in_to_first_company(self):
		response, user = self._sign_in_to(FIRST_COMPANY)
		self.assertEqual(response.status_code, 302, response.data[:300])
		self.assertTrue(response.headers["Location"].endswith("/panel"))
		self.assertEqual(user, MEMBER)
		self.assertEqual(self.h.session_count(MEMBER), 1)
		self.assertEqual(self.memberships.records(), EXPECTED_RECORDS)

	def test_cc_22_b_same_identity_cannot_open_second_company(self):
		response, user = self._sign_in_to(SECOND_COMPANY)
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertEqual(user, "Guest")
		self.assertEqual(self.h.session_count(MEMBER), 0)
		# Out of scope: the refused sign-in creates no membership and keeps the B record ended.
		self.assertEqual(self.memberships.records(), EXPECTED_RECORDS)


if __name__ == "__main__":
	unittest.main()
