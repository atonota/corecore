# SPDX-License-Identifier: MIT
"""TEN-13: ending a membership keeps two companies isolated.

Expected behaviour comes from task TEN-13:

- TEN-13-A: identity-sync makes the CC-P346 membership record of company A passive. The old A session
  of the member cannot create a record on the A site. The same member still creates a record on the
  B site of company B.
- TEN-13-B: the permitted operation of the same company succeeds. Another active member of company A
  creates a record on the A site. A user of company B without a company A membership is refused on
  the A site, with a carried B session and with a new A session.

The tests call the product where Frappe calls it: `OrganizationMembershipSync.close_membership_and_roles`
(identity-sync, CC-P346), the membership `on_update` hook, `on_session_creation` after sign-in and
`before_request` before every record write. The CC-10 stand-in supplies Frappe, so each company is an
isolated `ten-13` sample site in memory. No live site, Keycloak or customer data is used.
"""

import contextlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from platform_core.tests import test_cc_10 as cc_10
from platform_core.tests.test_cc_10 import FIRST_COMPANY, FIRST_SITE, MEMBER, SECOND_COMPANY, SECOND_SITE

REPO_ROOT = Path(__file__).resolve().parents[4]
ATONOTA_LOGIN_ROOT = str(REPO_ROOT / "identity" / "atonota_login")
COLLEAGUE = "ten13.colleague@example.test"
OUTSIDER = "ten13.outsider@example.test"
NOTE_PATH = "/api/resource/TEN13 Note"


class _SampleStore:
	"""`MembershipRecordStore` over the in-memory rows of the CC-10 stand-in."""

	def __init__(self, frappe):
		self.frappe = frappe

	def open_record_names(self, user, organization=None):
		return [
			name
			for name, row in self.frappe.db.rows.items()
			if row["user"] == user
			and row["status"] != "ended"
			and (not organization or row["organization"] == organization)
		]

	def end_record(self, record_name):
		from platform_core.identity import enterprise_membership

		row = self.frappe.db.rows[record_name]
		row["status"] = "ended"
		# The controller calls this hook on update (PLTOrganizationMembership.on_update).
		enterprise_membership.membership_on_update(self.frappe._dict(name=record_name, **row))

	def transaction(self):
		return contextlib.nullcontext()


class _SampleRoleRevoker:
	"""`CorporateRoleRevoker` that records which site revoked the roles of which user."""

	def __init__(self, frappe):
		self.frappe = frappe
		self.revoked = []

	def revoke_corporate_roles(self, user, *, user_doc=None, disable_user=True):
		self.revoked.append((self.frappe.local.site, user))
		return ["TEN13 Company Specialist"]


@unittest.skipIf(cc_10.REAL_FRAPPE, "the CC-10 stand-in keeps the sample memberships in memory")
class TestTen13MembershipEndIsolation(cc_10.TestCC10MembershipEndsOnlyThatCompany):
	def setUp(self):
		super().setUp()
		if ATONOTA_LOGIN_ROOT not in sys.path:
			sys.path.insert(0, ATONOTA_LOGIN_ROOT)
		# The CC-10 stand-in lacks the Frappe names that enterprise_membership imports.
		frappe_utils = sys.modules["frappe.utils"]
		for owner, name, stand_in in (
			(cc_10.frappe, "_", lambda text, context=None: text),
			(cc_10.frappe, "whitelist", lambda **_kwargs: lambda function: function),
			(frappe_utils, "get_datetime", lambda moment: moment),
			(frappe_utils, "get_system_timezone", lambda: "Europe/Istanbul"),
		):
			if not hasattr(owner, name):
				patcher = patch.object(owner, name, stand_in, create=True)
				patcher.start()
				self.addCleanup(patcher.stop)
		from platform_core.identity import enterprise_membership, site_membership

		self.frappe = cc_10.frappe
		self.notes = []
		self.revoker = _SampleRoleRevoker(self.frappe)
		self.sync = enterprise_membership.OrganizationMembershipSync(
			membership_store=_SampleStore(self.frappe),
			role_revoker=self.revoker,
			organization_reader=site_membership.site_organization,
		)
		rows = self.frappe.db.rows
		rows["ten13-colleague-a"] = {"organization": FIRST_COMPANY, "user": COLLEAGUE, "status": "active"}
		rows["ten13-outsider-b"] = {"organization": SECOND_COMPANY, "user": OUTSIDER, "status": "active"}

	def _open_session(self, site, organization, sid, user):
		"""Sign-in of `user`: Frappe opens the session and calls `on_session_creation`."""
		from platform_core.identity import session_policy

		self._use_site(site, organization)
		session = self.frappe._dict(
			sid=sid,
			user=user,
			data=self.frappe._dict(user=user, creation=cc_10.datetime.now().isoformat(sep=" ")),
		)
		self._use_session(session)
		self.frappe.local.session_obj = cc_10._SessionObject(session)
		session_policy.on_session_creation()
		return self.frappe.local.session_obj.stored

	def _create_note(self, site, organization, sid, user, stored):
		"""POST of a new record: `before_request` runs first, then Frappe inserts the record."""
		from platform_core.identity import session_policy

		self._use_site(site, organization)
		self._use_session(self.frappe._dict(sid=sid, user=user, data=self.frappe._dict(stored)))
		self.frappe.local.request.path = NOTE_PATH
		self.frappe.local.request.method = "POST"
		session_policy.before_request()
		self.notes.append((site, self.frappe.local.session.user))

	def _end_first_membership_by_identity_sync(self):
		self._use_site(FIRST_SITE, FIRST_COMPANY)
		return self.sync.close_membership_and_roles(MEMBER)

	def test_ten_13_a_passive_membership_blocks_old_session_record_create(self):
		first_sid, second_sid = "ten13a" + "a" * 26, "ten13b" + "b" * 26
		first = self._open_session(FIRST_SITE, FIRST_COMPANY, first_sid, MEMBER)
		second = self._open_session(SECOND_SITE, SECOND_COMPANY, second_sid, MEMBER)

		closed = self._end_first_membership_by_identity_sync()

		self.assertEqual(closed["closed_memberships"], [self.first])
		self.assertEqual(self.memberships.status(self.first), "ended")
		self.assertEqual(self.memberships.status(self.second), "active")
		self.assertEqual(self.revoker.revoked, [(FIRST_SITE, MEMBER)])
		self.assertEqual(self.cleared, [(FIRST_SITE, MEMBER)])
		with self.assertRaises(self.frappe.SessionExpired):
			self._create_note(FIRST_SITE, FIRST_COMPANY, first_sid, MEMBER, first)
		self.assertEqual(self.notes, [])
		self.assertEqual(self.deleted, [(first_sid, MEMBER, cc_10.session_policy.MEMBERSHIP_ENDED)])
		self.assertEqual(self.frappe.local.session.user, "Guest")

		self._create_note(SECOND_SITE, SECOND_COMPANY, second_sid, MEMBER, second)
		self.assertEqual(self.notes, [(SECOND_SITE, MEMBER)])

	def test_ten_13_b_same_company_permitted_create_succeeds(self):
		from platform_core.identity import session_policy, site_membership

		colleague_sid, outsider_sid = "ten13c" + "c" * 26, "ten13o" + "o" * 26
		colleague = self._open_session(FIRST_SITE, FIRST_COMPANY, colleague_sid, COLLEAGUE)
		outsider = self._open_session(SECOND_SITE, SECOND_COMPANY, outsider_sid, OUTSIDER)
		self._end_first_membership_by_identity_sync()

		self._create_note(FIRST_SITE, FIRST_COMPANY, colleague_sid, COLLEAGUE, colleague)
		self.assertEqual(self.notes, [(FIRST_SITE, COLLEAGUE)])
		self.assertEqual(self.cleared, [(FIRST_SITE, MEMBER)])

		# A company B user is refused on the A site: the carried B session and a new A session.
		with self.assertRaises(self.frappe.SessionExpired):
			self._create_note(FIRST_SITE, FIRST_COMPANY, outsider_sid, OUTSIDER, outsider)
		self._use_site(FIRST_SITE, FIRST_COMPANY)
		self.assertFalse(site_membership.may_open_session(OUTSIDER))
		new_sid = "ten13n" + "n" * 26
		fresh = self._open_session(FIRST_SITE, FIRST_COMPANY, new_sid, OUTSIDER)
		with self.assertRaises(self.frappe.SessionExpired):
			self._create_note(FIRST_SITE, FIRST_COMPANY, new_sid, OUTSIDER, fresh)
		self.assertEqual(
			[reason for _sid, _user, reason in self.deleted],
			[session_policy.SITE_MISMATCH, session_policy.MEMBERSHIP_ENDED],
		)
		self.assertEqual(self.notes, [(FIRST_SITE, COLLEAGUE)])


def load_tests(loader, standard_tests, pattern):
	"""Run only the TEN-13 tests here. The inherited CC-10 tests run in their own module."""
	names = [
		name
		for name in loader.getTestCaseNames(TestTen13MembershipEndIsolation)
		if name.startswith("test_ten_13")
	]
	return unittest.TestSuite(TestTen13MembershipEndIsolation(name) for name in names)
