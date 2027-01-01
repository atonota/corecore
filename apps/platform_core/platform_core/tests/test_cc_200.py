# SPDX-License-Identifier: MIT
"""CC-200: the permission cache of an open session follows a role change.

Sign-in reads the membership version together with the member's roles. A saved role change gives the
member a new version. On the next request `before_request` sees the older version, clears the cached
roles and permissions of the member and reads them again. The session stays open.

- CC-200-A: the member's role goes down to read. A new read request works.
- CC-200-B: an old write permission is cached. The update is refused after the role change.

The tests call the product where Frappe calls it: `on_session_creation` after sign-in, the User
`on_update` event (`site_membership.roles_changed`) and `before_request` on every request. Frappe's
role permission check is a small test double: it reads roles through a per-user cache. Only
`frappe.clear_cache(user=...)` empties that cache, like the cache another worker keeps. Each example
has its own site, member, session and stores, so the two examples share no data. When Frappe is not
installed, a small stand-in module supplies the Frappe parts that the product reads.
"""

import importlib.util
import sys
import types
import unittest
from datetime import datetime
from unittest.mock import patch


def _has_real_frappe() -> bool:
	module = sys.modules.get("frappe")
	if module is not None:
		return getattr(module, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class _Dict(dict):
	"""Attribute access like `frappe._dict`."""

	def __getattr__(self, name):
		return self.get(name)

	def __setattr__(self, name, attribute_value):
		self[name] = attribute_value


class _FrappeModule(types.ModuleType):
	"""Like real Frappe, `frappe.session` is the session of `frappe.local`."""

	@property
	def session(self):
		return getattr(self.local, "session", None)

	@session.setter
	def session(self, session):
		self.local.session = session


def _install_frappe_stand_in() -> None:
	"""Only the Frappe names that the session policy imports. The tests patch every service they use."""
	frappe = sys.modules.get("frappe") or types.ModuleType("frappe")
	if not hasattr(frappe, "local"):
		frappe.local = types.SimpleNamespace(session=_Dict())
	frappe.__class__ = _FrappeModule
	frappe.SessionExpired = getattr(
		frappe, "SessionExpired", type("SessionExpired", (Exception,), {"http_status_code": 401})
	)
	frappe.PermissionError = getattr(frappe, "PermissionError", PermissionError)
	frappe._dict = getattr(frappe, "_dict", _Dict)
	frappe.flags = getattr(frappe, "flags", None) or _Dict()
	frappe.form_dict = getattr(frappe, "form_dict", None) or _Dict()
	frappe.conf = getattr(frappe, "conf", None) or _Dict()
	frappe.log_error = getattr(frappe, "log_error", lambda *args, **kwargs: None)

	frappe_utils = sys.modules.get("frappe.utils") or types.ModuleType("frappe.utils")
	frappe_utils.cint = getattr(frappe_utils, "cint", lambda number: int(number or 0))
	frappe_utils.cstr = getattr(frappe_utils, "cstr", lambda text: "" if text is None else str(text))
	frappe_utils.now_datetime = getattr(frappe_utils, "now_datetime", datetime.now)
	frappe_utils.time_diff_in_seconds = getattr(
		frappe_utils, "time_diff_in_seconds", lambda later, earlier: 0
	)
	frappe.utils = frappe_utils
	auth = sys.modules.get("frappe.auth") or types.ModuleType("frappe.auth")
	auth.clear_cookies = getattr(auth, "clear_cookies", lambda: None)
	sessions = sys.modules.get("frappe.sessions") or types.ModuleType("frappe.sessions")
	sessions.delete_session = getattr(
		sessions, "delete_session", lambda sid=None, user=None, reason=None: None
	)
	sessions.clear_sessions = getattr(
		sessions, "clear_sessions", lambda user=None, keep_current=False, force=False: None
	)
	frappe.auth, frappe.sessions = auth, sessions

	# The shell caches and Keycloak are outside the role check. They get stand-ins too.
	shell_api = sys.modules.get("platform_core.shell.api") or types.ModuleType("platform_core.shell.api")
	shell_api.forget_user_bootstrap = getattr(shell_api, "forget_user_bootstrap", lambda user: None)
	keycloak_session = sys.modules.get("platform_core.identity.keycloak_session") or types.ModuleType(
		"platform_core.identity.keycloak_session"
	)
	keycloak_session.ensure_active = getattr(
		keycloak_session, "ensure_active", lambda sid, session_data, renew=True: True
	)
	keycloak_session.forget = getattr(keycloak_session, "forget", lambda sid: None)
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

RECORD_TYPE = "CC200 Deneme Kaydi"
READ_ROLE = "CC200 Okuyucu"
WRITE_ROLE = "CC200 Yazar"


class _Cache:
	"""Redis of one example. It holds the membership versions."""

	def __init__(self):
		self.values = {}

	def set_value(self, key, cached_value, expires_in_sec=None, **_kwargs):
		self.values[key] = cached_value

	def get_value(self, key, expires=False, use_local_cache=True, **_kwargs):
		return self.values.get(key)

	def delete_value(self, key, **_kwargs):
		self.values.pop(key, None)


class _Database:
	"""The part of `frappe.db` that the product reads. Commits run their callbacks at once."""

	def __init__(self):
		self.after_commit = _Callbacks()

	def commit(self):
		"""A sign-in starts a new transaction before it stores the session."""
		self.after_commit.run()

	def get_value(self, doctype, name, field, for_update=False):
		return name

	def get_single_value(self, doctype, field):
		return None

	def exists(self, doctype, filters=None):
		return None


class _Callbacks:
	def __init__(self):
		self.waiting = []

	def add(self, callback):
		self.waiting.append(callback)

	def run(self):
		waiting, self.waiting = self.waiting, []
		for callback in waiting:
			callback()


class _RolePermissions:
	"""Frappe's role permission check with its per-user role cache (test double).

	`saved` holds the roles in the database. `cached` holds the roles a worker read earlier. Only
	`clear_cache(user=...)` empties the cached roles of a user.
	"""

	def __init__(self):
		self.saved = {}
		self.cached = {}
		self.cleared = []

	def get_roles(self, user=None):
		user = user or frappe.session.user
		if user not in self.cached:
			self.cached[user] = sorted(self.saved.get(user, ()))
		return list(self.cached[user])

	def clear_cache(self, user=None, doctype=None):
		self.cleared.append(user)
		if user is None:
			self.cached.clear()
		else:
			self.cached.pop(user, None)

	def has_permission(self, doctype=None, ptype="read", doc=None, user=None, **_kwargs):
		roles = set(self.get_roles(user))
		if ptype == "read":
			return bool(roles & {READ_ROLE, WRITE_ROLE})
		return WRITE_ROLE in roles


class _SavedUser(_Dict):
	"""The saved User record that Frappe hands to the `on_update` event."""

	def __init__(self, name, roles, before_roles):
		super().__init__(name=name, roles=[_Dict(role=role) for role in roles])
		self.before = _Dict(name=name, roles=[_Dict(role=role) for role in before_roles])

	def get_doc_before_save(self):
		return self.before


class _SessionObject:
	def __init__(self, session):
		self.sid = session.sid
		self.session = session
		self.stored = None

	def update(self, force=False):
		self.stored = dict(self.session.data)
		return True


class _Request:
	"""A plain user request of the panel. It is not background polling."""

	def __init__(self):
		self.path = "/api/method/frappe.client.save"
		self.headers = {}
		self.form = {}
		self.args = {}


class _Example:
	"""One isolated example: its own site, member, session and stores."""

	def __init__(self, test, site, member, sid):
		self.test = test
		self.site = site
		self.member = member
		self.sid = sid
		self.permissions = _RolePermissions()
		self.cache = _Cache()
		self.db = _Database()
		self.deleted = []
		for name, replacement in (
			("get_roles", self.permissions.get_roles),
			("clear_cache", self.permissions.clear_cache),
			("has_permission", self.permissions.has_permission),
			("cache", self.cache),
			("db", self.db),
		):
			patcher = patch.object(frappe, name, replacement, create=True)
			patcher.start()
			test.addCleanup(patcher.stop)

	def sign_in(self, roles):
		"""Frappe opens a session on the site and then calls the `on_session_creation` hook."""
		self.permissions.saved[self.member] = set(roles)
		frappe.local.site = self.site
		session = frappe._dict(
			sid=self.sid,
			user=self.member,
			data=frappe._dict(user=self.member, creation=datetime.now().isoformat(sep=" ")),
		)
		self._use_session(session)
		frappe.local.session_obj = _SessionObject(session)
		session_policy.on_session_creation()
		return frappe.local.session_obj.stored

	def change_roles(self, roles):
		"""An administrator saves the member with other roles. Frappe then runs the `on_update` event."""
		before = self.permissions.saved.get(self.member, set())
		self.permissions.saved[self.member] = set(roles)
		site_membership.roles_changed(_SavedUser(self.member, sorted(roles), sorted(before)))
		self.db.after_commit.run()

	def request(self, stored, ptype):
		"""A later request: Frappe reads the stored session record, runs `before_request`, checks the role.

		Returns the session data that the request leaves in the session record.
		"""
		frappe.local.site = self.site
		session = frappe._dict(sid=self.sid, user=self.member, data=frappe._dict(stored))
		self._use_session(session)
		frappe.local.session_obj = _SessionObject(session)
		session_policy.before_request()
		# frappe.client.get and frappe.client.save check the role permission of the session user.
		if not frappe.has_permission(RECORD_TYPE, ptype, user=frappe.session.user):
			raise frappe.PermissionError(f"{ptype} on {RECORD_TYPE}")
		return frappe.local.session_obj.stored or dict(session.data)

	def _use_session(self, session):
		frappe.local.session = session
		if not REAL_FRAPPE:
			frappe.session = session


class TestCC200PermissionCacheFollowsRoleChange(unittest.TestCase):
	def setUp(self):
		saved = {
			name: getattr(frappe.local, name, None) for name in ("site", "session", "session_obj", "request")
		}
		self.addCleanup(self._restore, saved)
		self.deleted = []
		for target, replacement in (
			("frappe.sessions.delete_session", self._record_deleted_session),
			("frappe.auth.clear_cookies", lambda: None),
			("platform_core.identity.session_policy.verify_current_request", lambda after_auth=True: None),
			("platform_core.identity.session_policy.bind_current_session", lambda: None),
			(
				"platform_core.identity.keycloak_session.ensure_active",
				lambda sid, session_data, renew=True: True,
			),
			("platform_core.identity.keycloak_session.forget", lambda sid: None),
			("platform_core.identity.session_policy.mark_activity", lambda sid, user: None),
			("platform_core.identity.session_policy.forget_session", lambda sid, user: None),
			# Lifetime, idle time and company membership are other rules (G-43, CC-10).
			("platform_core.identity.session_policy._lifespan_reached", lambda: False),
			("platform_core.identity.session_policy._idle_limit_reached", lambda sid: False),
			("platform_core.identity.site_membership.site_organization", lambda: ""),
		):
			patcher = patch(target, replacement)
			patcher.start()
			self.addCleanup(patcher.stop)
		frappe.flags.pop("identity_sign_in_pending", None)
		frappe.local.request = _Request()

	def _restore(self, saved):
		for name, saved_value in saved.items():
			setattr(frappe.local, name, saved_value)
		if not REAL_FRAPPE:
			frappe.session = frappe.local.session

	def _record_deleted_session(self, sid=None, user=None, reason=None):
		self.deleted.append((sid, user, reason))

	def _example(self, label):
		return _Example(
			self,
			site=f"cc200-{label}.example.test",
			member=f"cc200.{label}@example.test",
			sid=f"cc200{label}" + label[0] * 26,
		)

	def test_cc_200_a_role_lowered_to_read_new_read_request_works(self):
		example = self._example("okuma")
		stored = example.sign_in({WRITE_ROLE})
		access = stored[session_policy.ACCESS_FIELD]
		self.assertEqual(access["roles"], [WRITE_ROLE])
		self.assertEqual(access["version"], site_membership.membership_version(example.member))
		# The first request fills the cached roles with the write role.
		stored = example.request(stored, "write")

		example.change_roles({READ_ROLE})

		stored = example.request(stored, "read")
		# The session stays open. The cached roles and permissions were computed again.
		self.assertEqual(self.deleted, [])
		self.assertIn(example.member, example.permissions.cleared)
		self.assertEqual(stored[session_policy.ACCESS_FIELD]["roles"], [READ_ROLE])
		self.assertEqual(
			stored[session_policy.ACCESS_FIELD]["version"], site_membership.membership_version(example.member)
		)
		self.assertEqual(frappe.session.user, example.member)

	def test_cc_200_b_old_write_permission_update_is_refused(self):
		example = self._example("yazma")
		stored = example.sign_in({READ_ROLE, WRITE_ROLE})
		# The update works while the member holds the write role, and the roles are now cached.
		stored = example.request(stored, "write")
		old_version = stored[session_policy.ACCESS_FIELD]["version"]

		example.change_roles({READ_ROLE})
		self.assertNotEqual(site_membership.membership_version(example.member), old_version)

		# The open session still holds the old version and the old write role.
		with self.assertRaises(frappe.PermissionError):
			example.request(stored, "write")
		self.assertEqual(self.deleted, [])
		refreshed = frappe.local.session_obj.stored
		self.assertEqual(refreshed[session_policy.ACCESS_FIELD]["roles"], [READ_ROLE])
		# The refreshed session reads again without a new refresh.
		cleared = list(example.permissions.cleared)
		example.request(refreshed, "read")
		self.assertEqual(example.permissions.cleared, cleared)

	def test_save_without_role_change_keeps_the_version(self):
		example = self._example("ayni")
		stored = example.sign_in({READ_ROLE})
		version = stored[session_policy.ACCESS_FIELD]["version"]

		example.change_roles({READ_ROLE})

		self.assertEqual(site_membership.membership_version(example.member), version)
		example.request(stored, "read")
		self.assertEqual(example.permissions.cleared, [])


if __name__ == "__main__":
	unittest.main()
