# SPDX-License-Identifier: MIT
"""CC-06: a Frappe cookie session works only on the company site that opened it.

Each company has its own Frappe site. A session opened on the first site carries that site and its member.
The same session on the second site ends with 401 `SessionExpired`, so no record of that site is read.

The tests call the product where Frappe calls it: the `on_session_creation` hook after sign-in and the
`before_request` hook on every request (hooks.py). Keycloak is the outside service. The tests answer for it
with a stand-in. When Frappe is not installed, a small stand-in module supplies the Frappe parts the
session policy reads. The tests need no Frappe site.
"""

import importlib.util
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


class _Dict(dict):
	"""Attribute access like `frappe._dict`."""

	def __getattr__(self, name):
		return self.get(name)

	def __setattr__(self, name, attribute_value):
		self[name] = attribute_value


class _Cache:
	"""The part of `frappe.cache` that the session policy uses, kept in memory."""

	def __init__(self):
		self.values = {}

	def set_value(self, key, cached_value, expires_in_sec=None):
		self.values[key] = cached_value

	def get_value(self, key, expires=False, use_local_cache=True):
		return self.values.get(key)

	def delete_value(self, key):
		self.values.pop(key, None)


def _install_frappe_stand_in() -> None:
	frappe = types.ModuleType("frappe")

	frappe.SessionExpired = type("SessionExpired", (Exception,), {"http_status_code": 401})
	frappe._dict = _Dict
	frappe.local = types.SimpleNamespace()
	frappe.flags = _Dict()
	frappe.form_dict = _Dict()
	frappe.cache = _Cache()
	frappe.session = _Dict()
	frappe.log_error = lambda *args, **kwargs: None
	# A site without `keycloak_organization_id` checks no company membership (CC-10).
	frappe.conf = _Dict()
	# CC-200: sign-in reads the member's roles, and an older version clears the member's cache.
	frappe.get_roles = lambda user=None: []
	frappe.clear_cache = lambda user=None, doctype=None: None

	def set_user(user):
		frappe.local.session.user = user
		frappe.session = frappe.local.session

	frappe.set_user = set_user

	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.cint = lambda number: int(number or 0)
	frappe_utils.cstr = lambda text: "" if text is None else str(text)
	frappe_utils.now_datetime = datetime.now

	def time_diff_in_seconds(later, earlier):
		if isinstance(earlier, str):
			earlier = datetime.fromisoformat(earlier)
		return (later - earlier).total_seconds()

	frappe_utils.time_diff_in_seconds = time_diff_in_seconds
	frappe.utils = frappe_utils

	auth = types.ModuleType("frappe.auth")
	auth.clear_cookies = lambda: None
	sessions = types.ModuleType("frappe.sessions")
	sessions.delete_session = lambda sid=None, user=None, reason=None: None
	frappe.auth, frappe.sessions = auth, sessions

	# The shell bootstrap cache and Keycloak are outside the session policy. They get stand-ins too.
	shell_api = types.ModuleType("platform_core.shell.api")
	shell_api.forget_user_bootstrap = lambda user: None
	keycloak_session = types.ModuleType("platform_core.identity.keycloak_session")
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

from platform_core.identity import session_policy

FIRST_SITE = "birinci-sirket.example.test"
SECOND_SITE = "ikinci-sirket.example.test"
MEMBER = "uye.ornek@example.test"
SID = "cc06" + "a" * 28
HOOKS = Path(__file__).resolve().parents[1] / "hooks.py"


class _Request:
	"""A plain user request of the panel. It is not background polling."""

	def __init__(self):
		self.path = "/api/method/frappe.client.get"
		self.headers = {}
		self.form = {}
		self.args = {}


class _SessionObject:
	"""Frappe's `Session` object. `update(force=True)` stores the session data in the session record."""

	def __init__(self, session):
		self.sid = session.sid
		self.session = session
		self.stored = None

	def update(self, force=False):
		self.stored = dict(self.session.data)
		return True


class TestCC06SiteBoundSession(unittest.TestCase):
	def setUp(self):
		saved = {
			name: getattr(frappe.local, name, None) for name in ("site", "session", "session_obj", "request")
		}

		def restore():
			for name, saved_value in saved.items():
				setattr(frappe.local, name, saved_value)
			if not REAL_FRAPPE:
				frappe.session = frappe.local.session

		self.addCleanup(restore)
		self.deleted = []
		for target, replacement in (
			("frappe.sessions.delete_session", self._record_deleted_session),
			("frappe.auth.clear_cookies", lambda: None),
			# Keycloak confirms that its sign-in session is still open.
			(
				"platform_core.identity.keycloak_session.ensure_active",
				lambda sid, session_data, renew=True: True,
			),
			("platform_core.identity.keycloak_session.forget", lambda sid: None),
			("platform_core.identity.session_policy.mark_activity", lambda sid, user: None),
			("platform_core.identity.session_policy.forget_session", lambda sid, user: None),
		):
			patcher = patch(target, replacement)
			patcher.start()
			self.addCleanup(patcher.stop)
		frappe.flags.pop("identity_sign_in_pending", None)
		frappe.local.request = _Request()

	def _record_deleted_session(self, sid=None, user=None, reason=None):
		self.deleted.append((sid, user, reason))

	def _use_site(self, site):
		frappe.local.site = site

	def _use_session(self, session):
		frappe.local.session = session
		if not REAL_FRAPPE:
			frappe.session = session

	def _sign_in_on_first_site(self):
		"""Frappe opens the session on the first site and then calls the `on_session_creation` hook."""
		self._use_site(FIRST_SITE)
		session = frappe._dict(
			sid=SID,
			user=MEMBER,
			data=frappe._dict(
				user=MEMBER,
				creation=session_policy.now_datetime().isoformat(sep=" "),
				keycloak_iss="https://kimlik.example.test/realms/platform",
				keycloak_sub="uye-kimligi-1",
			),
		)
		self._use_session(session)
		frappe.local.session_obj = _SessionObject(session)
		session_policy.on_session_creation()
		return frappe.local.session_obj.stored

	def _resume(self, site, stored):
		"""A later request: Frappe reads the stored session record on the site the request reached."""
		self._use_site(site)
		self._use_session(frappe._dict(sid=SID, user=MEMBER, data=frappe._dict(stored)))

	def test_cc_06_a_session_returns_company_and_member(self):
		stored = self._sign_in_on_first_site()
		self.assertEqual(stored[session_policy.SITE_FIELD], FIRST_SITE)
		self.assertEqual(stored[session_policy.MEMBER_FIELD], MEMBER)

		self._resume(FIRST_SITE, stored)
		session_policy.before_request()

		self.assertEqual(self.deleted, [])
		self.assertEqual(
			session_policy.session_member(),
			{
				"site": FIRST_SITE,
				"user": MEMBER,
				"issuer": "https://kimlik.example.test/realms/platform",
				"subject": "uye-kimligi-1",
			},
		)

	def test_cc_06_b_second_company_cannot_read_with_first_session(self):
		stored = self._sign_in_on_first_site()
		# The session record reaches the second company's site, for example in a restored backup.
		self._resume(SECOND_SITE, stored)

		with self.assertRaises(frappe.SessionExpired):
			session_policy.before_request()

		self.assertEqual(self.deleted, [(SID, MEMBER, session_policy.SITE_MISMATCH)])
		self.assertEqual(frappe.local.session.user, "Guest")
		with self.assertRaises(frappe.SessionExpired):
			session_policy.session_member()

	def test_session_without_site_binding_ends(self):
		self._use_site(FIRST_SITE)
		self._use_session(frappe._dict(sid=SID, user=MEMBER, data=frappe._dict(user=MEMBER)))

		with self.assertRaises(frappe.SessionExpired):
			session_policy.before_request()
		self.assertEqual(self.deleted, [(SID, MEMBER, session_policy.SITE_MISMATCH)])

	def test_session_of_another_member_ends(self):
		stored = self._sign_in_on_first_site()
		self._use_site(FIRST_SITE)
		self._use_session(frappe._dict(sid=SID, user="baska.uye@example.test", data=frappe._dict(stored)))

		with self.assertRaises(frappe.SessionExpired):
			session_policy.before_request()
		self.assertEqual(self.deleted, [(SID, "baska.uye@example.test", session_policy.SITE_MISMATCH)])

	def test_keycloak_sign_in_stores_the_binding_itself(self):
		# During the Keycloak sign-in the callback writes and stores all session values (sign_in.py).
		frappe.flags.identity_sign_in_pending = True
		self.addCleanup(frappe.flags.pop, "identity_sign_in_pending", None)
		self._sign_in_on_first_site()

		self.assertIsNone(frappe.local.session_obj.stored)
		self.assertEqual(frappe.local.session.data[session_policy.SITE_FIELD], FIRST_SITE)
		self.assertEqual(frappe.local.session.data[session_policy.MEMBER_FIELD], MEMBER)

	def test_hooks_call_the_site_check(self):
		hooks = HOOKS.read_text(encoding="utf-8")
		self.assertIn('"platform_core.identity.session_policy.before_request"', hooks)
		self.assertIn(
			'on_session_creation = ["platform_core.identity.session_policy.on_session_creation"]', hooks
		)


if __name__ == "__main__":
	unittest.main()
