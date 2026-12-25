# SPDX-License-Identifier: MIT
"""CC-33: a role change never takes the “Tenant Admin” role from the tenant's last active admin.

The tests call `platform_core.api.identity.set_user_role_profiles`, the panel's entry point.
The real `api.identity` and `identity.user_admin` code runs. Only the Frappe services (session,
database, User document) are replaced by an in-memory site, so no bench is needed. The fake User
save copies the profile roles into the user's roles, as Frappe does for a non-empty profile list.
Each test builds its own site: two admins and one member. All people are made up.
When Frappe is not installed, small stand-in modules supply only the imported names.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

TENANT_ADMIN = "Tenant Admin"
ISSUER = "https://idpass.example.test/realms/cc33"
FIRST_ADMIN = "cc33.birinci@example.test"
SECOND_ADMIN = "cc33.ikinci@example.test"
MEMBER = "cc33.uye@example.test"
SYSTEM_MANAGER = "cc33.sistem@example.test"
ADMIN_PROFILE = "CC33 Admin Profile"
MEMBER_PROFILE = "CC33 Member Profile"
EDITOR_PROFILE = "CC33 Editor Profile"
MEMBER_ROLE = "CC33 Member"
EDITOR_ROLE = "CC33 Editor"


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class _ValidationError(Exception):
	http_status_code = 417


class _PermissionError(Exception):
	http_status_code = 403


class _DoesNotExistError(_ValidationError):
	http_status_code = 404


class _AuthenticationError(Exception):
	http_status_code = 401


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Modules that need a Frappe bench, a database driver or a network client."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	frappe = _module(
		"frappe",
		whitelist=decorator,
		_=lambda text, context=None: text,
		ValidationError=_ValidationError,
		PermissionError=_PermissionError,
		DoesNotExistError=_DoesNotExistError,
		AuthenticationError=_AuthenticationError,
	)
	identity = _module("platform_core.identity")
	identity.__path__ = [str(PACKAGE / "identity")]
	api = _module("platform_core.api")
	api.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"frappe.utils": _module("frappe.utils", validate_email_address=lambda address: address),
		"platform_core.api": api,
		"platform_core.identity": identity,
		"platform_core.identity.site_settings": _module("platform_core.identity.site_settings", issuer=None),
		"platform_core.identity.login_accounts": _module(
			"platform_core.identity.login_accounts",
			_TRANSPORT_ERRORS=(OSError,),
			_identity_sync_origin=None,
			_send=None,
		),
		"platform_core.identity.service_client": _module(
			"platform_core.identity.service_client",
			identity_sync_bearer=None,
			invalidate_identity_sync_bearer=None,
		),
		"platform_core.identity.anonymization": _module("platform_core.identity.anonymization"),
		"platform_core.identity.provisioning": _module("platform_core.identity.provisioning"),
		"platform_core.identity.service_token": _module("platform_core.identity.service_token"),
		"platform_core.identity.sign_in": _module("platform_core.identity.sign_in"),
		"platform_core.identity.reconciliation": _module(
			"platform_core.identity.reconciliation", list_linked_identities=None
		),
		"platform_core.identity.safe_errors": _module(
			"platform_core.identity.safe_errors", safe_errors=lambda function: function
		),
		# CC-72: the company switch endpoint checks the session first.
		"platform_core.shell.http": _module("platform_core.shell.http", require_session=lambda: None),
	}


def _load():
	names = ("platform_core.api.identity", "platform_core.identity.user_admin")
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return tuple(importlib.import_module(name) for name in names)


identity_api, user_admin = _load()


def _matches(row: dict, filters: dict) -> bool:
	for key, wanted in filters.items():
		if isinstance(wanted, tuple) and wanted[0] == "in":
			if row.get(key) not in wanted[1]:
				return False
		elif row.get(key) != wanted:
			return False
	return True


class FakeUser:
	"""The User document. A save copies the roles of a non-empty profile list, as Frappe does."""

	def __init__(self, site: "FakeSite", name: str):
		self.site = site
		self.name = name
		self.flags = SimpleNamespace(ignore_permissions=False)
		self.role_profiles = [SimpleNamespace(role_profile=p) for p in site.users[name]["role_profiles"]]
		self.roles = [SimpleNamespace(role=role) for role in sorted(site.users[name]["roles"])]

	def set(self, field: str, rows: list[dict]) -> None:
		setattr(self, field, [SimpleNamespace(**row) for row in rows])

	def save(self) -> None:
		record = self.site.users[self.name]
		profiles = [row.role_profile for row in self.role_profiles]
		if profiles:
			self.roles = [
				SimpleNamespace(role=role)
				for role in sorted(set().union(*(self.site.profiles[p] for p in profiles)))
			]
		record["role_profiles"] = profiles
		record["roles"] = {row.role for row in self.roles}


class FakeSite:
	"""One tenant site in memory. Every user here is a linked Website User of the tenant."""

	def __init__(self):
		self.session = SimpleNamespace(user=None)
		self.locked: list[tuple[str, bool]] = []
		# Permission rows of the roles (CC-203). Each row is a dict with `parent`, `role` and the rights.
		self.docperms: list[dict] = []
		self.custom_docperms: list[dict] = []
		self.profiles = {
			ADMIN_PROFILE: {TENANT_ADMIN},
			MEMBER_PROFILE: {MEMBER_ROLE},
			EDITOR_PROFILE: {EDITOR_ROLE},
		}
		self.users = {
			FIRST_ADMIN: self._user([ADMIN_PROFILE], {TENANT_ADMIN}),
			SECOND_ADMIN: self._user([ADMIN_PROFILE], {TENANT_ADMIN}),
			MEMBER: self._user([MEMBER_PROFILE], {MEMBER_ROLE}),
			SYSTEM_MANAGER: self._user([], {"System Manager"}, user_type="System User"),
		}

	@staticmethod
	def _user(profiles: list[str], roles: set[str], user_type: str = "Website User") -> dict:
		return {"role_profiles": profiles, "roles": roles, "enabled": 1, "user_type": user_type}

	def _table(self, doctype: str) -> list[dict]:
		if doctype == "Has Role":
			rows = [
				{"parenttype": "Role Profile", "parentfield": "roles", "parent": name, "role": role}
				for name, roles in self.profiles.items()
				for role in roles
			]
			return rows + [
				{"parenttype": "User", "parentfield": "roles", "parent": name, "role": role}
				for name, user in self.users.items()
				for role in user["roles"]
			]
		if doctype == "User Role Profile":
			return [
				{"parenttype": "User", "parentfield": "role_profiles", "parent": name, "role_profile": p}
				for name, user in self.users.items()
				for p in user["role_profiles"]
			]
		if doctype == "User":
			return [{"name": name, **user} for name, user in self.users.items()]
		if doctype == "DocPerm":
			return [{"permlevel": 0, "if_owner": 0, "docstatus": 0, **row} for row in self.docperms]
		if doctype == "Custom DocPerm":
			return [{"permlevel": 0, "if_owner": 0, "docstatus": 0, **row} for row in self.custom_docperms]
		if doctype == "Role":
			roles = {role for roles in self.profiles.values() for role in roles}
			roles |= {"System Manager"}
			return [{"name": role, "desk_access": int(role == "System Manager")} for role in roles]
		raise AssertionError(f"unexpected table {doctype}")

	def get_all(self, doctype, filters=None, pluck=None, limit=None, fields=None, distinct=False):
		rows = [row for row in self._table(doctype) if _matches(row, filters or {})]
		if limit:
			rows = rows[:limit]
		if pluck:
			values = [row[pluck] for row in rows]
			return sorted(set(values)) if distinct else values
		if fields:
			return [SimpleNamespace(**{field: row.get(field, 0) for field in fields}) for row in rows]
		return rows

	def get_values(self, doctype, filters, fieldname, for_update=False, pluck=False):
		"""`frappe.db.get_values` with one field. The lock is recorded."""
		if pluck is not True or not isinstance(fieldname, str):
			raise AssertionError(f"unexpected get_values {fieldname} {pluck}")
		self.locked.append((doctype, for_update))
		return self.get_all(doctype, filters=filters, pluck=fieldname)

	def get_value(self, doctype, name, fields):
		if doctype != "User" or fields != ["name", "user_type"]:
			raise AssertionError(f"unexpected get_value {doctype} {fields}")
		user = self.users.get(name)
		return (name, user["user_type"]) if user else None

	def exists(self, doctype, name):
		if doctype == "Role Profile":
			return name in self.profiles
		if doctype == "PLT Identity Link":
			return name["issuer"] == ISSUER and name["user"] in self.users
		raise AssertionError(f"unexpected exists {doctype}")

	def throw(self, message, exc=None, title=None):
		raise (exc or _ValidationError)(message)

	def get_roles(self, user=None):
		return sorted(self.users[user or self.session.user]["roles"])

	def frappe(self) -> SimpleNamespace:
		return SimpleNamespace(
			session=self.session,
			form_dict={},
			db=SimpleNamespace(get_value=self.get_value, get_values=self.get_values, exists=self.exists),
			get_all=self.get_all,
			get_doc=lambda doctype, name: FakeUser(self, name),
			get_roles=self.get_roles,
			parse_json=__import__("json").loads,
			throw=self.throw,
			PermissionError=user_admin.frappe.PermissionError,
			ValidationError=user_admin.frappe.ValidationError,
			DoesNotExistError=user_admin.frappe.DoesNotExistError,
		)


class LastTenantAdminCase(unittest.TestCase):
	def setUp(self):
		self.site = FakeSite()
		fake = self.site.frappe()
		for target in (identity_api, user_admin):
			patcher = patch.object(target, "frappe", fake)
			patcher.start()
			self.addCleanup(patcher.stop)
		patcher = patch.object(user_admin, "site_settings", SimpleNamespace(issuer=lambda: ISSUER))
		patcher.start()
		self.addCleanup(patcher.stop)

	def call(self, caller: str, user: str, role_profiles: list[str]) -> dict:
		"""The panel's request: the session of `caller` posts to the endpoint."""
		self.site.session.user = caller
		return identity_api.set_user_role_profiles(user=user, role_profiles=role_profiles)

	def roles(self, user: str) -> set[str]:
		return self.site.users[user]["roles"]


class TestCC33(LastTenantAdminCase):
	def test_cc_33_a_first_admin_becomes_member_and_second_admin_still_manages(self):
		"""CC-33-A: the first admin is made a member. The second admin manages the members."""
		changed = self.call(SYSTEM_MANAGER, FIRST_ADMIN, [MEMBER_PROFILE])

		self.assertEqual(changed["roles"], [MEMBER_ROLE])
		self.assertNotIn(TENANT_ADMIN, self.roles(FIRST_ADMIN))
		self.assertIn(TENANT_ADMIN, self.roles(SECOND_ADMIN))

		managed = self.call(SECOND_ADMIN, MEMBER, [EDITOR_PROFILE])

		self.assertEqual(managed, {"user": MEMBER, "role_profiles": [EDITOR_PROFILE], "roles": [EDITOR_ROLE]})
		self.assertEqual(self.roles(MEMBER), {EDITOR_ROLE})

	def test_cc_33_b_last_admin_keeps_the_admin_role(self):
		"""CC-33-B: taking the role from the remaining admin is refused. The admin keeps the right."""
		self.call(SYSTEM_MANAGER, FIRST_ADMIN, [MEMBER_PROFILE])

		with self.assertRaises(user_admin.LastTenantAdmin) as refused:
			self.call(SYSTEM_MANAGER, SECOND_ADMIN, [MEMBER_PROFILE])

		self.assertEqual(refused.exception.http_status_code, 409)
		# The holders were read with a row lock, so a parallel change waits for this one.
		self.assertIn(("Has Role", True), self.site.locked)
		self.assertIn(("User", True), self.site.locked)
		self.assertEqual(self.roles(SECOND_ADMIN), {TENANT_ADMIN})
		self.assertEqual(self.site.users[SECOND_ADMIN]["role_profiles"], [ADMIN_PROFILE])
		# The admin still manages the members after the refused change.
		managed = self.call(SECOND_ADMIN, MEMBER, [EDITOR_PROFILE])
		self.assertEqual(managed["roles"], [EDITOR_ROLE])

	def test_cc_33_disabled_admin_does_not_count(self):
		"""A disabled holder of the role is not an active admin. The last active admin stays."""
		self.site.users[FIRST_ADMIN]["enabled"] = 0

		with self.assertRaises(user_admin.LastTenantAdmin):
			self.call(SYSTEM_MANAGER, SECOND_ADMIN, [MEMBER_PROFILE])

		self.assertEqual(self.roles(SECOND_ADMIN), {TENANT_ADMIN})

	def test_cc_33_profile_that_keeps_the_role_is_allowed(self):
		"""A change that keeps the role on the last admin is not a removal."""
		self.site.users[FIRST_ADMIN]["roles"] = {MEMBER_ROLE}

		changed = self.call(SYSTEM_MANAGER, SECOND_ADMIN, [ADMIN_PROFILE, EDITOR_PROFILE])

		self.assertEqual(changed["roles"], sorted({TENANT_ADMIN, EDITOR_ROLE}))

	def test_cc_33_empty_profile_list_keeps_the_roles(self):
		"""Frappe keeps the roles of an empty profile list, so the last admin is not touched."""
		self.site.users[FIRST_ADMIN]["roles"] = {MEMBER_ROLE}

		changed = self.call(SYSTEM_MANAGER, SECOND_ADMIN, [])

		self.assertEqual(changed["roles"], [TENANT_ADMIN])


if __name__ == "__main__":
	unittest.main()
