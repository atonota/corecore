# SPDX-License-Identifier: MIT
"""CC-P346 trial site: a fake idpass Keycloak and an in-memory Frappe tenant site.

`test_cc_p346.py` runs its tests on these fakes. No live Keycloak or Frappe site is contacted.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

PACKAGE = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGE.parents[2]
IDENTITY_SYNC_ROOT = REPO_ROOT / "identity" / "identity_sync"
ATONOTA_LOGIN_ROOT = REPO_ROOT / "identity" / "atonota_login"

TRIAL_SITE = "cc-p346.localhost"
ISSUER = "http://identity.cc-p346.localhost:8660/realms/platform"
ORG_ID = "1a2b3c4d-0000-4000-8000-0000000346aa"
ORG_ALIAS = "cc-p346-org"
TENANT_NAME = "cc-p346"
MEMBERSHIP_DOCTYPE = "PLT Organization Membership"
POLICY_DOCTYPE = "PLT Organization Sign-in Policy"
LINK_DOCTYPE = "PLT Identity Link"
ENTERPRISE_ROLE = "enterprise-sso-required"

CORPORATE_PROFILE = "CCP346 Company Specialist Profile"
CORPORATE_ROLES = ("CCP346 Company Specialist", "Tenant Admin")

MEMBER_EMAIL = "cc-p346.member@example.test"
MEMBER_SUB = "6f1c2a9e-0d4b-4c8e-9a51-0000000346a1"
STAYING_EMAIL = "cc-p346.staying@example.test"
STAYING_SUB = "6f1c2a9e-0d4b-4c8e-9a51-0000000346a2"
ONLY_IDPASS_SUB = "6f1c2a9e-0d4b-4c8e-9a51-0000000346a3"
ADMIN_EMAIL = "cc-p346.admin@example.test"
UNUSED_BOOTSTRAP_FIELD = "not-used-in-fake"
DIFFERENCES_EXIT_CODE = 3
ERROR_EXIT_CODE = 1


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class FakePermissionError(PermissionError):
	http_status_code = 403


class FakeValidationError(ValueError):
	http_status_code = 417


class AttrDict(dict):
	def __getattr__(self, key: str):
		return self.get(key)

	def __setattr__(self, key: str, assigned: object) -> None:
		self[key] = assigned


def _matches_filters(row: dict, filters: dict | None) -> bool:
	for field, wanted in (filters or {}).items():
		current = row.get(field)
		if isinstance(wanted, tuple):
			operator, operand = wanted[0], wanted[1]
			if operator == "in" and current not in operand:
				return False
			if operator == "!=" and current == operand:
				return False
		elif current != wanted:
			return False
	return True


class FakeIdpassKeycloak:
	"""In-memory idpass (Keycloak) server for both `identity-sync` and `compare-memberships`."""

	def __init__(self) -> None:
		self.organizations: dict[str, dict[str, str]] = {
			ORG_ID: {"id": ORG_ID, "alias": ORG_ALIAS, "name": "CC-P346 Deneme Sirketi"}
		}
		self.users: dict[str, dict[str, object]] = {}
		self.members: dict[str, set[str]] = {ORG_ID: set()}
		self.admin_calls: list[tuple[str, str, object]] = []

	def register_member(self, subject: str, email: str, *, in_organization: bool = True) -> None:
		self.users[subject] = {
			"id": subject,
			"email": email,
			"emailVerified": True,
			"enabled": True,
			"firstName": "Deneme",
			"lastName": "Uye",
		}
		if in_organization:
			self.members[ORG_ID].add(subject)
		else:
			self.members[ORG_ID].discard(subject)

	def leave_organization(self, subject: str, organization_id: str = ORG_ID) -> None:
		self.members.get(organization_id, set()).discard(subject)

	# --- identity_sync KeycloakAdmin adapter interface ---

	def get_user(self, subject: str) -> dict[str, object] | None:
		found = self.users.get(subject)
		return copy.deepcopy(found) if found is not None else None

	def get_user_snapshot(self, subject: str):
		from identity_sync.keycloak_admin import snapshot_from_user
		from identity_sync.mapping import Organization

		found = self.users.get(subject)
		if found is None:
			return None
		if not found.get("enabled"):
			return snapshot_from_user(found, ())
		orgs = [
			Organization(id=org["id"], alias=org["alias"], name=org["name"])
			for org_id, org in sorted(self.organizations.items())
			if subject in self.members.get(org_id, set())
		]
		return snapshot_from_user(found, orgs)

	def get_organization(self, organization_id: str):
		from identity_sync.mapping import Organization

		org = self.organizations.get(organization_id)
		if org is None:
			return None
		return Organization(id=org["id"], alias=org["alias"], name=org["name"])

	def find_organization(self, name: str, alias: str):
		for org in self.organizations.values():
			if org["name"] == name and org["alias"] == alias:
				return self.get_organization(org["id"])
		return None

	# --- atonota-login compare-memberships Admin REST caller interface ---

	def __call__(self, method: str, path: str, payload: object = None):
		self.admin_calls.append((method, path, payload))
		if method != "GET":
			return 204, None
		route, query = [*path.split("?", 1), ""][:2]
		parts = route.strip("/").split("/")
		if parts[0] == "organizations" and len(parts) >= 2 and parts[1] in self.organizations:
			org_id = parts[1]
			if len(parts) == 2:
				return 200, dict(self.organizations[org_id])
			if parts[2:] == ["members"]:
				params = dict(pair.split("=") for pair in query.split("&") if "=" in pair)
				start = int(params.get("first", "0"))
				size = int(params.get("max", "100"))
				ordered = sorted(self.members.get(org_id, set()))[start : start + size]
				return 200, [{"id": sub, "email": f"{sub}@example.test"} for sub in ordered]
		return 404, None

	def writes(self) -> list[tuple[str, str, object]]:
		return [call for call in self.admin_calls if call[0] != "GET"]


class TrialFrappeDocument:
	"""In-memory Frappe document running real `PLTOrganizationMembership` and `User` hooks."""

	def __init__(self, site: "CCP346TrialSite", fields: dict[str, object], *, unsaved: bool) -> None:
		self._site = site
		self._unsaved = unsaved
		self.is_new = self._check_unsaved
		self._before_save: TrialFrappeDocument | None = None
		self.flags = AttrDict(ignore_permissions=False)
		for key, field_val in fields.items():
			setattr(self, key, copy.deepcopy(field_val))
		if self.doctype == "User":
			self.roles = [AttrDict(row) for row in getattr(self, "roles", None) or []]
			self.role_profiles = [AttrDict(row) for row in getattr(self, "role_profiles", None) or []]
		if not hasattr(self, "name"):
			self.name = None

	def _check_unsaved(self) -> bool:
		return self._unsaved

	def get(self, key: str, default: object = None) -> object:
		return getattr(self, key, default)

	def set(self, key: str, assigned: object) -> None:
		if self.doctype == "User" and key in ("roles", "role_profiles"):
			rows = [AttrDict(row) for row in assigned or []]
			setattr(self, key, rows)
			if key == "role_profiles":
				expanded: list[AttrDict] = []
				for profile_row in rows:
					profile_name = profile_row.get("role_profile")
					for role_name in self._site.role_profiles.get(str(profile_name), ()):
						if not any(existing.get("role") == role_name for existing in expanded):
							expanded.append(AttrDict(role=role_name))
				self.roles = expanded
			return
		setattr(self, key, assigned)

	def update(self, values: dict[str, object]) -> "TrialFrappeDocument":
		for key, assigned in values.items():
			self.set(key, assigned)
		return self

	def get_doc_before_save(self) -> "TrialFrappeDocument | None":
		return self._before_save

	def has_desk_access(self) -> bool:
		return getattr(self, "user_type", "Website User") != "Website User"

	def has_permission(self, permtype: str = "read", *, debug: bool = False, user: str | None = None) -> bool:
		if self.doctype == MEMBERSHIP_DOCTYPE:
			controller = self._site.membership_controller
			return bool(controller.has_permission(self, permtype, debug=debug, user=user))
		return True

	def insert(self, ignore_permissions: bool = False) -> "TrialFrappeDocument":
		if not ignore_permissions and not self._site.check_doc_permission(self, "create"):
			self._site.throw("No permission to create record.", FakePermissionError)
		if self.doctype == MEMBERSHIP_DOCTYPE:
			self._site.membership_controller.before_insert(self)
			self._site.membership_controller.validate(self)
		if not self.name:
			if self.doctype == "User":
				self.name = str(self.email)
			else:
				self._site.sequence += 1
				self.name = f"CCP346-{self._site.sequence:04d}"
		self._site.store_doc(self)
		self._unsaved = False
		if self.doctype == MEMBERSHIP_DOCTYPE:
			self._site.membership_controller.on_update(self)
		return self

	def save(self, ignore_permissions: bool = False) -> "TrialFrappeDocument":
		if self._unsaved:
			return self.insert(ignore_permissions=ignore_permissions)
		if not ignore_permissions and not self._site.check_doc_permission(self, "write"):
			self._site.throw("No permission to write record.", FakePermissionError)
		stored = self._site.tables[self.doctype][str(self.name)]
		self._before_save = TrialFrappeDocument(self._site, copy.deepcopy(stored), unsaved=False)
		if self.doctype == MEMBERSHIP_DOCTYPE:
			for immutable in ("organization", "user"):
				if getattr(self, immutable, None) != getattr(self._before_save, immutable, None):
					self._site.throw(f"{immutable} cannot be changed once set.", FakeValidationError)
			self._site.membership_controller.validate(self)
		if self.doctype == "User" and self._site.fail_next_user_save:
			self._site.fail_next_user_save = False
			raise RuntimeError("Simulated User save failure")
		self._site.store_doc(self)
		if self.doctype == MEMBERSHIP_DOCTYPE:
			self._site.membership_controller.on_update(self)
		elif self.doctype == "User":
			self._site.site_membership.roles_changed(self)
		return self

	def delete(self, ignore_permissions: bool = False) -> None:
		self._site.delete_doc(self.doctype, str(self.name), ignore_permissions=ignore_permissions)


class CCP346TrialSite:
	"""Isolated `cc-p346.localhost` trial Frappe site with savepoints and controller hooks."""

	def __init__(self) -> None:
		self.site = TRIAL_SITE
		self.sequence = 0
		self.fail_next_user_save = False
		self.cleared_sessions: list[str] = []
		self.cache_store: dict[str, object] = {}
		self.savepoints: dict[str, dict[str, dict[str, dict[str, object]]]] = {}
		self.role_profiles: dict[str, tuple[str, ...]] = {CORPORATE_PROFILE: CORPORATE_ROLES}
		self.roles_table: dict[str, int] = {
			"CCP346 Company Specialist": 0,
			"Tenant Admin": 0,
			"System Manager": 1,
		}
		self.tables: dict[str, dict[str, dict[str, object]]] = {
			MEMBERSHIP_DOCTYPE: {},
			POLICY_DOCTYPE: {},
			LINK_DOCTYPE: {},
			"User": {},
			"PLT Identity Deletion": {},
		}
		self.user_roles_by_session: dict[str, set[str]] = {
			"Administrator": {"Administrator", "System Manager"},
			ADMIN_EMAIL: {"System Manager", "Tenant Admin"},
		}
		self.frappe = self._build_frappe()
		self.membership_controller = None
		self.enterprise_membership = None
		self.enterprise_sync = None
		self.provisioning = None
		self.identity_endpoints = None
		self.site_membership = None

	def _build_frappe(self) -> types.ModuleType:
		mod = types.ModuleType("frappe")
		mod.AuthenticationError = type("AuthenticationError", (Exception,), {"http_status_code": 401})
		mod.PermissionError = FakePermissionError
		mod.ValidationError = FakeValidationError
		mod.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
		mod.DoesNotExistError = LookupError
		mod.log_error = lambda **_kwargs: None
		mod._dict = AttrDict
		mod._ = lambda text, context=None: text
		mod.whitelist = lambda **_kwargs: lambda fn: fn
		mod.conf = AttrDict(
			keycloak_organization_id=ORG_ID,
			identity_keycloak_only=1,
			kimlik_deletion_hmac_key="cc-p346-fake-hmac-key",
			platform_subscriptions={},
		)
		mod.flags = AttrDict()
		mod.form_dict = AttrDict()
		mod.local = SimpleNamespace(
			site=self.site,
			session=AttrDict(user="Administrator", data=AttrDict()),
			conf=mod.conf,
			request=None,
			identity_service_claims=None,
		)
		mod.session = mod.local.session
		mod.throw = self.throw
		mod.only_for = self._only_for
		mod.has_permission = self._has_permission
		mod.get_roles = self._get_roles
		mod.set_user = self._set_user
		mod.get_all = self._get_all
		mod.get_doc = self._get_doc
		mod.new_doc = self._new_doc
		mod.delete_doc = self.delete_doc
		mod.clear_cache = lambda **_kwargs: None
		mod.parse_json = json.loads
		mod.cache = SimpleNamespace(
			get_value=lambda key, **_kw: self.cache_store.get(key),
			set_value=lambda key, val, **_kw: self.cache_store.__setitem__(key, val),
			delete_value=lambda key: self.cache_store.pop(key, None),
		)
		mod.db = SimpleNamespace(
			exists=self._db_exists,
			get_value=self._db_get_value,
			get_values=self._db_get_values,
			set_value=self._db_set_value,
			delete=self._db_delete,
			commit=lambda: None,
			rollback=self._db_rollback,
			savepoint=self._db_savepoint,
			release_savepoint=lambda name: self.savepoints.pop(name, None),
			after_commit=SimpleNamespace(add=lambda fn: fn()),
		)
		return mod

	@staticmethod
	def throw(message: str, exc: type[BaseException] = FakeValidationError, **_kwargs) -> None:
		raise exc(message)

	def _set_user(self, user: str) -> None:
		self.frappe.local.session.user = user

	def _get_roles(self, user: str | None = None) -> list[str]:
		target = user or self.frappe.local.session.user
		if target in self.tables["User"]:
			rows = self.tables["User"][target].get("roles") or []
			return sorted({row["role"] for row in rows if row.get("role")})
		return sorted(self.user_roles_by_session.get(target, set()))

	def _only_for(self, roles) -> None:
		wanted = {roles} if isinstance(roles, str) else set(roles)
		held = set(self._get_roles())
		if self.frappe.local.session.user != "Administrator" and held.isdisjoint(wanted):
			raise FakePermissionError("Not permitted")

	def check_doc_permission(self, doc: TrialFrappeDocument, permtype: str) -> bool:
		if doc.doctype == MEMBERSHIP_DOCTYPE:
			return doc.has_permission(permtype, user=self.frappe.local.session.user)
		return True

	def _has_permission(self, doctype: str, ptype: str = "read", doc: object = None, **_kw) -> bool:
		if doctype == MEMBERSHIP_DOCTYPE:
			probe = (
				doc
				if isinstance(doc, TrialFrappeDocument)
				else TrialFrappeDocument(self, {"doctype": MEMBERSHIP_DOCTYPE}, unsaved=False)
			)
			if ptype in {"create", "write", "delete", "cancel", "submit", "amend"}:
				return probe.has_permission(ptype, user=self.frappe.local.session.user)
			return "System Manager" in self._get_roles() or self.frappe.local.session.user == "Administrator"
		return True

	def store_doc(self, doc: TrialFrappeDocument) -> None:
		if doc.doctype == MEMBERSHIP_DOCTYPE:
			self.tables[MEMBERSHIP_DOCTYPE][str(doc.name)] = {
				"doctype": MEMBERSHIP_DOCTYPE,
				"name": str(doc.name),
				"organization": doc.organization,
				"user": doc.user,
				"status": doc.status,
				"added_by": getattr(doc, "added_by", None),
			}
		elif doc.doctype == "User":
			self.tables["User"][str(doc.name)] = {
				"doctype": "User",
				"name": str(doc.name),
				"email": str(getattr(doc, "email", doc.name)),
				"first_name": getattr(doc, "first_name", ""),
				"last_name": getattr(doc, "last_name", None),
				"user_type": getattr(doc, "user_type", "Website User"),
				"enabled": int(getattr(doc, "enabled", 1)),
				"roles": [dict(row) for row in doc.roles],
				"role_profiles": [dict(row) for row in doc.role_profiles],
			}
		elif doc.doctype == LINK_DOCTYPE:
			self.tables[LINK_DOCTYPE][str(doc.name)] = {
				"doctype": LINK_DOCTYPE,
				"name": str(doc.name),
				"issuer": doc.issuer,
				"subject": doc.subject,
				"user": doc.user,
				"modified": self.sequence,
			}
		elif doc.doctype == POLICY_DOCTYPE:
			self.tables[POLICY_DOCTYPE][str(doc.name)] = {
				"doctype": POLICY_DOCTYPE,
				"name": str(doc.name),
				"organization": doc.organization,
				"enterprise_sso_required": int(doc.enterprise_sso_required),
			}

	def _new_doc(self, doctype: str) -> TrialFrappeDocument:
		return TrialFrappeDocument(self, {"doctype": doctype}, unsaved=True)

	def _get_doc(self, arg1: object, arg2: object = None) -> TrialFrappeDocument:
		if isinstance(arg1, dict):
			return TrialFrappeDocument(self, arg1, unsaved=True)
		doctype = str(arg1)
		name = str(arg2)
		stored = self.tables.get(doctype, {}).get(name)
		if stored is None:
			raise LookupError(f"{doctype} {name} not found")
		return TrialFrappeDocument(self, copy.deepcopy(stored), unsaved=False)

	def delete_doc(self, doctype: str, name: str, ignore_permissions: bool = False, **_kw) -> None:
		doc = self._get_doc(doctype, name)
		if not ignore_permissions and not self.check_doc_permission(doc, "delete"):
			self.throw("No permission to delete record.", FakePermissionError)
		if doctype == MEMBERSHIP_DOCTYPE:
			self.membership_controller.on_trash(doc)
		self.tables[doctype].pop(name, None)

	def _db_savepoint(self, name: str) -> None:
		self.savepoints[name] = copy.deepcopy(self.tables)

	def _db_rollback(self, *, save_point: str | None = None) -> None:
		if save_point and save_point in self.savepoints:
			self.tables = copy.deepcopy(self.savepoints[save_point])

	def _db_exists(self, doctype: str, filters: object = None) -> str | None:
		if doctype == "Role Profile" and isinstance(filters, str):
			return filters if filters in self.role_profiles else None
		if doctype == "DocType" and isinstance(filters, str):
			return filters
		table = self.tables.get(doctype, {})
		if isinstance(filters, str):
			return filters if filters in table else None
		for name, row in table.items():
			if _matches_filters(row, filters if isinstance(filters, dict) else {}):
				return name
		return None

	def _db_get_value(
		self,
		doctype: str,
		filters: object,
		fieldname: object = "name",
		*,
		as_dict: bool = False,
		for_update: bool = False,
	):
		if doctype == "DocType":
			return str(filters)
		table = self.tables.get(doctype, {})
		matched = None
		if isinstance(filters, str):
			matched = table.get(filters)
		elif isinstance(filters, dict):
			for row in table.values():
				if _matches_filters(row, filters):
					matched = row
					break
		if matched is None:
			return None
		if isinstance(fieldname, list):
			if as_dict:
				return AttrDict({col: matched.get(col) for col in fieldname})
			return tuple(matched.get(col) for col in fieldname)
		return matched.get(str(fieldname))

	def _db_get_values(
		self,
		doctype: str,
		filters: dict,
		fieldname: object = "name",
		*,
		for_update: bool = False,
		pluck: bool = False,
	):
		rows = [row for row in self.tables.get(doctype, {}).values() if _matches_filters(row, filters)]
		if isinstance(fieldname, list):
			return [tuple(row.get(col) for col in fieldname) for row in rows]
		if pluck:
			return [row.get(str(fieldname)) for row in rows]
		return [(row.get(str(fieldname)),) for row in rows]

	def _db_set_value(self, doctype: str, name: str, field: object, assigned: object = None, **_kw) -> None:
		row = self.tables[doctype][name]
		if isinstance(field, dict):
			row.update(field)
		else:
			row[str(field)] = assigned

	def _db_delete(self, doctype: str, filters: dict | None = None) -> None:
		if not filters:
			self.tables[doctype].clear()
			return
		to_remove = [
			name for name, row in self.tables.get(doctype, {}).items() if _matches_filters(row, filters)
		]
		for name in to_remove:
			del self.tables[doctype][name]

	def _get_all(
		self,
		doctype: str,
		filters: dict | None = None,
		fields: list[str] | None = None,
		pluck: str | None = None,
		distinct: bool = False,
		order_by: str | None = None,
		**_kw,
	):
		if doctype == "Has Role":
			parent_filter = (filters or {}).get("parent")
			wanted_profiles = parent_filter[1] if isinstance(parent_filter, tuple) else [parent_filter]
			collected = [
				AttrDict(role=role_name)
				for profile_name in wanted_profiles
				for role_name in self.role_profiles.get(str(profile_name), ())
			]
			return [row["role"] for row in collected] if pluck == "role" else collected
		if doctype == "Role":
			name_filter = (filters or {}).get("name")
			candidates = name_filter[1] if isinstance(name_filter, tuple) else [name_filter]
			desk_filter = (filters or {}).get("desk_access")
			matched_roles = [
				role_name
				for role_name in candidates
				if role_name in self.roles_table
				and (desk_filter is None or self.roles_table[role_name] == desk_filter)
			]
			return matched_roles if pluck == "name" else [AttrDict(name=r) for r in matched_roles]
		rows = [row for row in self.tables.get(doctype, {}).values() if _matches_filters(row, filters or {})]
		if order_by == "modified desc":
			rows = sorted(rows, key=lambda r: r.get("modified", 0), reverse=True)
		elif order_by and "organization asc" in order_by:
			rows = sorted(rows, key=lambda r: (r.get("organization", ""), r.get("name", "")))
		if pluck:
			extracted = [row.get(pluck) for row in rows]
			return list(dict.fromkeys(extracted)) if distinct else extracted
		if fields:
			return [AttrDict({col: row.get(col) for col in fields}) for row in rows]
		return [AttrDict(row) for row in rows]
