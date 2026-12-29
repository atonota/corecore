# SPDX-License-Identifier: MIT
"""CC-10: a member whose membership ended loses access only to that company.

Each company has its own Frappe site. The site setting `keycloak_organization_id` names the company of
the site. A `PLT Organization Membership` record holds a user's membership of one company.

The test member belongs to company A and company B. Only the A membership is removed:

- CC-10-A: the A record is deleted. A request to the B site still reads B data.
- CC-10-B: the A membership ends. The open A session is refused on the next request.

The tests call the product where Frappe calls it: `on_session_creation` after sign-in, `before_request`
on every request, and the membership record events (`on_update`, `on_trash`). When Frappe is not
installed, a small stand-in module supplies the Frappe parts that the product reads. The membership
records then live in memory. The tests need no Frappe site.
"""

import importlib.util
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


def _has_real_frappe() -> bool:
	module = sys.modules.get("frappe")
	if module is not None:
		return getattr(module, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()
MEMBERSHIP = "PLT Organization Membership"


class _Dict(dict):
	"""Attribute access like `frappe._dict`."""

	def __getattr__(self, name):
		return self.get(name)

	def __setattr__(self, name, attribute_value):
		self[name] = attribute_value


class _Cache:
	def __init__(self):
		self.values = {}

	def set_value(self, key, cached_value, expires_in_sec=None):
		self.values[key] = cached_value

	def get_value(self, key, expires=False, use_local_cache=True):
		return self.values.get(key)

	def delete_value(self, key):
		self.values.pop(key, None)


def _matches(row: dict, filters: dict) -> bool:
	for field, wanted in filters.items():
		if isinstance(wanted, tuple) and wanted[0] == "!=":
			if row.get(field) == wanted[1]:
				return False
		elif row.get(field) != wanted:
			return False
	return True


class _Database:
	"""The part of `frappe.db` that the product reads, with the membership records in memory."""

	def __init__(self):
		self.rows = {}

	def get_single_value(self, doctype, field):
		return None

	def exists(self, doctype, filters=None):
		if doctype != MEMBERSHIP:
			return None
		for name, row in self.rows.items():
			if _matches({"name": name, **row}, filters or {}):
				return name
		return None


class _FrappeModule(types.ModuleType):
	"""Like real Frappe, `frappe.session` is the session of `frappe.local`."""

	@property
	def session(self):
		return getattr(self.local, "session", None)

	@session.setter
	def session(self, session):
		self.local.session = session


def _install_frappe_stand_in() -> None:
	frappe = sys.modules.get("frappe") or types.ModuleType("frappe")
	if not hasattr(frappe, "local"):
		frappe.local = types.SimpleNamespace(session=_Dict())
	frappe.__class__ = _FrappeModule

	frappe.SessionExpired = getattr(
		frappe, "SessionExpired", type("SessionExpired", (Exception,), {"http_status_code": 401})
	)
	frappe._dict = _Dict
	frappe.flags = getattr(frappe, "flags", None) or _Dict()
	frappe.form_dict = getattr(frappe, "form_dict", None) or _Dict()
	frappe.cache = getattr(frappe, "cache", None) or _Cache()
	frappe.log_error = lambda *args, **kwargs: None
	frappe.conf = _Dict()
	frappe.db = _Database()

	class _NewRecord(_Dict):
		def insert(self):
			name = f"cc10-new-{len(frappe.db.rows)}"
			frappe.db.rows[name] = {key: self[key] for key in ("organization", "user", "status")}
			self.name = name
			return self

	frappe.get_doc = lambda values: _NewRecord(values)
	frappe.clear_cache = lambda user=None, doctype=None: None
	# CC-200: sign-in reads the member's roles together with the membership version.
	frappe.get_roles = lambda user=None: []

	def set_user(user):
		frappe.local.session.user = user

	frappe.set_user = set_user

	frappe_utils = sys.modules.get("frappe.utils") or types.ModuleType("frappe.utils")
	frappe_utils.cint = lambda number: int(number or 0)
	frappe_utils.cstr = lambda text: "" if text is None else str(text)
	frappe_utils.now_datetime = datetime.now
	frappe_utils.time_diff_in_seconds = getattr(
		frappe_utils, "time_diff_in_seconds", lambda later, earlier: 0
	)
	frappe.utils = frappe_utils

	auth = sys.modules.get("frappe.auth") or types.ModuleType("frappe.auth")
	auth.clear_cookies = lambda: None
	sessions = sys.modules.get("frappe.sessions") or types.ModuleType("frappe.sessions")
	sessions.delete_session = lambda sid=None, user=None, reason=None: None
	sessions.clear_sessions = lambda user=None, keep_current=False, force=False: None
	frappe.auth, frappe.sessions = auth, sessions

	# The shell caches and Keycloak are outside the membership check. They get stand-ins too.
	shell_api = sys.modules.get("platform_core.shell.api") or types.ModuleType("platform_core.shell.api")
	shell_api.forget_user_bootstrap = lambda user: None
	keycloak_session = sys.modules.get("platform_core.identity.keycloak_session") or types.ModuleType(
		"platform_core.identity.keycloak_session"
	)
	keycloak_session.ensure_active = lambda sid, session_data, renew=True: True
	keycloak_session.forget = lambda sid: None

	sys.modules.update(
		{
			"frappe": frappe,
			"frappe.utils": frappe_utils,
			"frappe.auth": auth,
			"frappe.sessions": sessions,
			"platform_core.shell.api": shell_api,
			"platform_core.identity.keycloak_session": keycloak_session,
		}
	)


if not REAL_FRAPPE:
	_install_frappe_stand_in()

import frappe

from platform_core.identity import session_policy, site_membership

FIRST_SITE = "a-sirketi.example.test"
SECOND_SITE = "b-sirketi.example.test"
FIRST_COMPANY = "test-cc10-org-a"
SECOND_COMPANY = "test-cc10-org-b"
MEMBER = "cc10.uye@example.test"
FIRST_SID = "cc10a" + "a" * 27
SECOND_SID = "cc10b" + "b" * 27
PACKAGE = Path(__file__).resolve().parents[1]
CONTROLLER = (
	PACKAGE / "identity" / "doctype" / "plt_organization_membership" / "plt_organization_membership.py"
)


class _Request:
	"""A plain user request of the panel. It is not background polling."""

	def __init__(self):
		self.path = "/api/method/frappe.client.get_list"
		self.headers = {}
		self.form = {}
		self.args = {}


class _SessionObject:
	def __init__(self, session):
		self.sid = session.sid
		self.session = session
		self.stored = None

	def update(self, force=False):
		self.stored = dict(self.session.data)
		return True


class _Memberships:
	"""Adds, ends and deletes membership records through the authorized identity-sync path."""

	def add(self, organization: str) -> str:
		if REAL_FRAPPE:
			from platform_core.identity import enterprise_membership

			with enterprise_membership.identity_sync_write():
				return (
					frappe.get_doc(
						{
							"doctype": MEMBERSHIP,
							"organization": organization,
							"user": MEMBER,
							"status": "active",
						}
					)
					.insert()
					.name
				)
		name = f"cc10-{organization}"
		frappe.db.rows[name] = {"organization": organization, "user": MEMBER, "status": "active"}
		return name

	def end(self, name: str) -> None:
		if REAL_FRAPPE:
			from platform_core.identity import enterprise_membership

			with enterprise_membership.identity_sync_write():
				doc = frappe.get_doc(MEMBERSHIP, name)
				doc.status = "ended"
				doc.save()  # The controller calls `site_membership.close_membership` on update.
			return
		frappe.db.rows[name]["status"] = "ended"
		site_membership.close_membership(_Dict(name=name, **frappe.db.rows[name]))

	def delete(self, name: str) -> None:
		if REAL_FRAPPE:
			from platform_core.identity import enterprise_membership

			with enterprise_membership.identity_sync_write():
				frappe.delete_doc(MEMBERSHIP, name)  # The controller calls `membership_deleted` on trash.
			return
		# Frappe calls `on_trash` before it removes the row.
		site_membership.membership_deleted(_Dict(name=name, **frappe.db.rows[name]))
		del frappe.db.rows[name]

	def status(self, name: str):
		if REAL_FRAPPE:
			return frappe.db.get_value(MEMBERSHIP, name, "status")
		row = frappe.db.rows.get(name)
		return row and row["status"]


class TestCC10MembershipEndsOnlyThatCompany(unittest.TestCase):
	def setUp(self):
		saved = {
			name: getattr(frappe.local, name, None) for name in ("site", "session", "session_obj", "request")
		}
		self.addCleanup(self._restore, saved)
		self.deleted = []
		self.cleared = []
		self.forgotten = []
		self.forgotten_bootstrap = []
		self.conf = {}
		for target, replacement in (
			("frappe.sessions.delete_session", self._record_deleted_session),
			("frappe.sessions.clear_sessions", self._record_cleared_sessions),
			("frappe.clear_cache", self._record_forgotten_cache),
			("platform_core.shell.api.forget_user_bootstrap", self._record_forgotten_bootstrap),
			("frappe.auth.clear_cookies", lambda: None),
			(
				"platform_core.identity.keycloak_session.ensure_active",
				lambda sid, session_data, renew=True: True,
			),
			("platform_core.identity.keycloak_session.forget", lambda sid: None),
			("platform_core.identity.session_policy.mark_activity", lambda sid, user: None),
			("platform_core.identity.session_policy.forget_session", lambda sid, user: None),
			# Lifetime and idle time are other rules (G-43). Here the session is fresh and active.
			("platform_core.identity.session_policy._lifespan_reached", lambda: False),
			("platform_core.identity.session_policy._idle_limit_reached", lambda sid: False),
			("platform_core.identity.site_membership.site_organization", lambda: self.conf.get("org", "")),
		):
			patcher = patch(target, replacement)
			patcher.start()
			self.addCleanup(patcher.stop)
		frappe.flags.pop("identity_sign_in_pending", None)
		frappe.local.request = _Request()
		self.memberships = _Memberships()
		if REAL_FRAPPE:
			from platform_core.identity.tests import helpers

			frappe.set_user("Administrator")
			helpers.ensure_user(MEMBER)
			frappe.db.delete(MEMBERSHIP, {"user": MEMBER})
			self.addCleanup(frappe.db.rollback)
		else:
			frappe.db.rows.clear()
		self.first = self.memberships.add(FIRST_COMPANY)
		self.second = self.memberships.add(SECOND_COMPANY)

	def _restore(self, saved):
		for name, saved_value in saved.items():
			setattr(frappe.local, name, saved_value)
		if not REAL_FRAPPE:
			frappe.session = frappe.local.session

	def _record_deleted_session(self, sid=None, user=None, reason=None):
		self.deleted.append((sid, user, reason))

	def _record_cleared_sessions(self, user=None, keep_current=False, force=False):
		self.cleared.append((frappe.local.site, user))

	def _record_forgotten_cache(self, user=None, doctype=None):
		self.forgotten.append(user)

	def _record_forgotten_bootstrap(self, user):
		self.forgotten_bootstrap.append(user)

	def _use_site(self, site, organization):
		frappe.local.site = site
		self.conf["org"] = organization

	def _use_session(self, session):
		frappe.local.session = session
		if not REAL_FRAPPE:
			frappe.session = session

	def _sign_in(self, site, organization, sid):
		"""Frappe opens a session on the site and then calls the `on_session_creation` hook."""
		self._use_site(site, organization)
		session = frappe._dict(
			sid=sid,
			user=MEMBER,
			data=frappe._dict(user=MEMBER, creation=datetime.now().isoformat(sep=" ")),
		)
		self._use_session(session)
		frappe.local.session_obj = _SessionObject(session)
		session_policy.on_session_creation()
		return frappe.local.session_obj.stored

	def _request(self, site, organization, sid, stored):
		"""A later request: Frappe reads the stored session record and runs `before_request`."""
		self._use_site(site, organization)
		self._use_session(frappe._dict(sid=sid, user=MEMBER, data=frappe._dict(stored)))
		session_policy.before_request()
		return session_policy.session_member()

	def _admin_on_first_site(self, action):
		"""The administrator of company A changes the A membership on the A site."""
		self._use_site(FIRST_SITE, FIRST_COMPANY)
		if REAL_FRAPPE:
			frappe.set_user("Administrator")
		action(self.first)

	def test_cc_10_a_deleted_first_membership_keeps_second_company_readable(self):
		first_stored = self._sign_in(FIRST_SITE, FIRST_COMPANY, FIRST_SID)
		second_stored = self._sign_in(SECOND_SITE, SECOND_COMPANY, SECOND_SID)
		self.assertEqual(first_stored[site_membership.SESSION_FIELD], self.first)
		self.assertEqual(second_stored[site_membership.SESSION_FIELD], self.second)

		self._admin_on_first_site(self.memberships.delete)

		# The saved permissions of the removed membership are void, only on the A site.
		self.assertEqual(self.cleared, [(FIRST_SITE, MEMBER)])
		self.assertIn(MEMBER, self.forgotten)
		self.assertIn(MEMBER, self.forgotten_bootstrap)
		# Out of scope: the B membership is never removed.
		self.assertIsNone(self.memberships.status(self.first))
		self.assertEqual(self.memberships.status(self.second), "active")

		member = self._request(SECOND_SITE, SECOND_COMPANY, SECOND_SID, second_stored)
		self.assertEqual(member["site"], SECOND_SITE)
		self.assertEqual(member["user"], MEMBER)
		self.assertEqual(site_membership.active_membership(MEMBER, SECOND_COMPANY), self.second)
		self.assertEqual(self.deleted, [])

		with self.assertRaises(frappe.SessionExpired):
			self._request(FIRST_SITE, FIRST_COMPANY, FIRST_SID, first_stored)
		self.assertEqual(self.deleted, [(FIRST_SID, MEMBER, session_policy.MEMBERSHIP_ENDED)])

	def test_cc_10_b_ended_company_refuses_request_of_open_session(self):
		first_stored = self._sign_in(FIRST_SITE, FIRST_COMPANY, FIRST_SID)
		self._request(FIRST_SITE, FIRST_COMPANY, FIRST_SID, first_stored)
		self.assertEqual(self.deleted, [])

		self._admin_on_first_site(self.memberships.end)
		self.assertEqual(self.cleared, [(FIRST_SITE, MEMBER)])
		self.assertIn(MEMBER, self.forgotten)

		with self.assertRaises(frappe.SessionExpired):
			self._request(FIRST_SITE, FIRST_COMPANY, FIRST_SID, first_stored)
		self.assertEqual(self.deleted, [(FIRST_SID, MEMBER, session_policy.MEMBERSHIP_ENDED)])
		self.assertEqual(frappe.local.session.user, "Guest")
		self.assertEqual(self.memberships.status(self.second), "active")

	def test_only_second_company_remains_after_first_history_is_purged(self):
		self._admin_on_first_site(self.memberships.end)
		if REAL_FRAPPE:
			frappe.db.delete(MEMBERSHIP, {"name": self.first})
		else:
			del frappe.db.rows[self.first]
		stored = self._sign_in(FIRST_SITE, FIRST_COMPANY, FIRST_SID)
		with self.assertRaises(frappe.SessionExpired):
			self._request(FIRST_SITE, FIRST_COMPANY, FIRST_SID, stored)
		second = self._sign_in(SECOND_SITE, SECOND_COMPANY, SECOND_SID)
		self._request(SECOND_SITE, SECOND_COMPANY, SECOND_SID, second)
		self.assertEqual(self.deleted, [(FIRST_SID, MEMBER, session_policy.MEMBERSHIP_ENDED)])

	def test_new_session_after_end_is_refused_too(self):
		self._admin_on_first_site(self.memberships.end)
		stored = self._sign_in(FIRST_SITE, FIRST_COMPANY, FIRST_SID)
		self.assertEqual(stored[site_membership.SESSION_FIELD], "")

		with self.assertRaises(frappe.SessionExpired):
			self._request(FIRST_SITE, FIRST_COMPANY, FIRST_SID, stored)
		self.assertEqual(self.deleted, [(FIRST_SID, MEMBER, session_policy.MEMBERSHIP_ENDED)])

	def test_new_session_after_delete_is_refused_too(self):
		# A deleted membership leaves an ended record. A new sign-in to the A site gets no access.
		self._admin_on_first_site(self.memberships.delete)
		stored = self._sign_in(FIRST_SITE, FIRST_COMPANY, FIRST_SID)

		with self.assertRaises(frappe.SessionExpired):
			self._request(FIRST_SITE, FIRST_COMPANY, FIRST_SID, stored)
		self.assertEqual(self.deleted, [(FIRST_SID, MEMBER, session_policy.MEMBERSHIP_ENDED)])
		second_stored = self._sign_in(SECOND_SITE, SECOND_COMPANY, SECOND_SID)
		self._request(SECOND_SITE, SECOND_COMPANY, SECOND_SID, second_stored)
		self.assertEqual(len(self.deleted), 1)

	def test_ending_on_another_site_keeps_sessions_of_this_site(self):
		# The B site holds a record of company A. Ending it there is not the A site's business.
		self._use_site(SECOND_SITE, SECOND_COMPANY)
		self.memberships.end(self.first)
		self.assertEqual(self.cleared, [])
		self.assertIn(MEMBER, self.forgotten)

	def test_site_without_company_does_not_check_membership(self):
		stored = self._sign_in(FIRST_SITE, "", FIRST_SID)
		self.assertNotIn(site_membership.SESSION_FIELD, stored)
		self._admin_on_first_site(self.memberships.end)
		self._request(FIRST_SITE, "", FIRST_SID, stored)
		self.assertEqual(self.deleted, [])

	def test_controller_closes_membership_on_end_and_delete(self):
		controller = CONTROLLER.read_text(encoding="utf-8")
		self.assertIn("def on_update(self):", controller)
		self.assertIn("def on_trash(self):", controller)
		self.assertIn("enterprise_membership.membership_on_update(self)", controller)
		self.assertIn("enterprise_membership.membership_on_trash(self)", controller)
		module = (PACKAGE / "identity" / "enterprise_membership.py").read_text(encoding="utf-8")
		self.assertIn("site_membership.close_membership(doc)", module)
		self.assertIn("site_membership.membership_deleted(doc)", module)


if __name__ == "__main__":
	unittest.main()
