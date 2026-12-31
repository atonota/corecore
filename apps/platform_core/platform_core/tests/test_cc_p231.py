# SPDX-License-Identifier: MIT
"""CC-P231: consent-bound user impersonation on a tenant site (SA-28, SA-44).

Expected behaviour from task CC-P231:

- Grant Frappe's `user_impersonate` (`impersonate` on `User`) permission type to the dedicated
  support role (`PLT Support Session`) and ship both as `platform_core` fixtures.
- Route Frappe's `frappe.core.doctype.user.user.impersonate` through `platform_core` so
  impersonation opens only when there is an active Press-verified support session carrying the
  `user_impersonate` scope AND separate explicit consent from the target user.
- Never grant an `Administrator` session and refuse impersonation when the target user holds
  `System Manager` (or `Administrator`).
- Record every write performed during an impersonation session in the append-only audit trail
  together with the `PLT Support Session` identifier and verified operator identity.
- Terminate the impersonation session on the server when consent is revoked (either by the target
  user or on Press) so the next request returns HTTP 401 or 403.

Acceptance scenarios run in isolated `cc-p231` trial sites using fictional data only:

- CC-P231-A: consented impersonation opens; the operator's writes appear in the site's audit trail
  together with the support session and operator identity.
- CC-P231-B: the target user holds `System Manager`; the server refuses impersonation.
- CC-P231-C: consent is revoked; the next request on the impersonation session returns 401 or 403.
"""

from __future__ import annotations

import ast
import copy
import importlib
import importlib.util
import io
import json
import sys
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

PACKAGE = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGE.parents[2]
FIXTURES_DIR = PACKAGE / "fixtures"
ROLE_FIXTURE_PATH = FIXTURES_DIR / "role.json"
CUSTOM_DOCPERM_FIXTURE_PATH = FIXTURES_DIR / "custom_docperm.json"
HOOKS_PATH = PACKAGE / "hooks.py"
SUPPORT_SESSION_DOCTYPE = "PLT Support Session"
SUPPORT_SESSION_ROLE = "PLT Support Session"
SUPPORT_SESSION_JSON = (
	PACKAGE / "identity" / "doctype" / "plt_support_session" / "plt_support_session.json"
)

OPERATOR_PRESS_USER = "destek.operator@cc-p231.example.test"
OPERATOR_ISSUER = "https://kimlik.cc-p231.example.test/realms/platform"
OPERATOR_SUBJECT = "00000000-0000-4000-8000-000000231a01"
KEYCLOAK_SESSION_ID = "00000000-0000-4000-8000-00000023151d"
CUSTOMER_OWNER = "musteri.sahip@cc-p231.example.test"
SUPPORT_LOCAL_USER = "support-session@cc-p231.example.test"
TARGET_MEMBER_USER = "aylin.kaya@cc-p231.example.test"
SECOND_MEMBER_USER = "burak.demir@cc-p231.example.test"
TENANT_ADMIN_USER = "kurum.yonetici@cc-p231.example.test"
SYSTEM_MANAGER_USER = "sistem.yonetici@cc-p231.example.test"


def _build_module(module_name: str, **attributes: object) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


class _AttrDict(dict):
	def __getattr__(self, key: str):
		return self.get(key)

	def __setattr__(self, key: str, assigned: object) -> None:
		self[key] = assigned


class _HttpReply(io.BytesIO):
	def __init__(self, body: dict, status: int = 200) -> None:
		super().__init__(json.dumps(body).encode("utf-8"))
		self.status = status

	def __enter__(self):
		return self

	def __exit__(self, *_unused: object) -> None:
		self.close()


class _TrialTransaction:
	"""Redis transaction stand-in: nothing is stored before ``execute``."""

	def __init__(self, cache: "_TrialCache", transaction: bool) -> None:
		if not transaction:
			raise AssertionError("The two commands must be one transaction.")
		self._cache = cache
		self._steps: list[tuple[str, str, object]] = []

	def __enter__(self) -> "_TrialTransaction":
		return self

	def __exit__(self, *_unused: object) -> None:
		self._steps.clear()

	def sadd(self, scoped: str, member: str) -> None:
		self._steps.append(("sadd", scoped, member))

	def expire(self, scoped: str, lifetime: int) -> None:
		self._steps.append(("expire", scoped, lifetime))

	def execute(self) -> None:
		for scoped in dict.fromkeys(step[1] for step in self._steps):
			self._cache._announce_write(scoped)
		for command, scoped, argument in self._steps:
			if command == "sadd":
				self._cache.sets.setdefault(scoped, set()).add(str(argument).encode())
			else:
				self._cache.lifetimes[scoped] = int(str(argument))


class _TrialCache:
	"""Site-scoped Redis stand-in supporting key values, hashes and TTL tracking."""

	def __init__(self, site_name: str) -> None:
		self._site_name = site_name
		self.entries: dict[str, object] = {}
		self.lifetimes: dict[str, int | None] = {}
		self.hashes: dict[str, dict[str, object]] = {}
		self.sets: dict[str, set[bytes]] = {}
		# The copies that one request keeps, like ``frappe.local.cache``.
		self.request_copies: dict[str, object] = {}
		# A write whose key has this marker is lost, like a write during a short connection failure.
		self.lost_write: str | None = None
		# Reading a set whose key has this marker fails.
		self.failed_read: str | None = None
		# A value whose key has this marker cannot be read, like during a short connection failure.
		self.unreadable_value: str | None = None
		# Called with the raw key before each write. A test uses it to run another request in between.
		self.before_write = None

	def _announce_write(self, raw_key: str) -> None:
		if self.before_write is not None:
			self.before_write(raw_key)

	def make_key(self, raw_key: str) -> str:
		return f"{self._site_name}|{raw_key}"

	def set_value(self, raw_key: str, stored_value: object, expires_in_sec: int | None = None) -> None:
		self._announce_write(raw_key)
		scoped = self.make_key(raw_key)
		self.request_copies[scoped] = copy.deepcopy(stored_value)
		if self.lost_write is not None and self.lost_write in raw_key:
			return
		self.entries[scoped] = copy.deepcopy(stored_value)
		self.lifetimes[scoped] = expires_in_sec

	def get_value(self, raw_key: str, *, use_local_cache: bool = True, **_unused: object):
		scoped = self.make_key(raw_key)
		if self.unreadable_value is not None and self.unreadable_value in raw_key:
			return None
		if not use_local_cache or scoped not in self.request_copies:
			self.request_copies[scoped] = copy.deepcopy(self.entries.get(scoped))
		return copy.deepcopy(self.request_copies[scoped])

	def get(self, scoped: str) -> object:
		if self.unreadable_value is not None and self.unreadable_value in scoped:
			raise ConnectionError(scoped)
		return copy.deepcopy(self.entries.get(scoped))

	def delete_value(self, raw_key: str) -> None:
		scoped = self.make_key(raw_key)
		self.request_copies.pop(scoped, None)
		self.entries.pop(scoped, None)
		self.lifetimes.pop(scoped, None)

	def delete(self, *scoped_keys: str) -> int:
		removed = 0
		for scoped in scoped_keys:
			if self.entries.pop(scoped, None) is not None:
				self.lifetimes.pop(scoped, None)
				removed += 1
		return removed

	def pipeline(self, transaction: bool = True) -> "_TrialTransaction":
		return _TrialTransaction(self, transaction)

	def smembers(self, name: str) -> set[bytes]:
		if self.failed_read is not None and self.failed_read in name:
			raise ConnectionError(name)
		return set(self.sets.get(self.make_key(name), ()))

	def hset(self, name: str, key: str, val: object) -> None:
		self.hashes.setdefault(self.make_key(name), {})[key] = copy.deepcopy(val)

	def hget(self, name: str, key: str):
		bucket = self.hashes.get(self.make_key(name), {})
		return copy.deepcopy(bucket.get(key))

	def hdel(self, name: str, key: str) -> None:
		self.hashes.get(self.make_key(name), {}).pop(key, None)


class _PressConsentHarness:
	"""Isolated Press trial plane running the real `press_tr.support.service` and `api.support`."""

	def __init__(self, *, site_name: str, initial_clock: datetime) -> None:
		self.site_name = site_name
		self.now = initial_clock
		self.cache = _TrialCache("press.cc-p231.example.test")
		self.consents: dict[str, _AttrDict] = {}
		self.comments: list[dict[str, object]] = []
		self.sites: dict[str, _AttrDict] = {
			site_name: _AttrDict(name=site_name, team="cc-p231-musteri-takim", status="Active")
		}
		self.teams: dict[str, str] = {"cc-p231-musteri-takim": CUSTOMER_OWNER}
		self.identity_links: dict[str, _AttrDict] = {
			OPERATOR_PRESS_USER: _AttrDict(
				name="ptr-link-cc-p231-op",
				user=OPERATOR_PRESS_USER,
				issuer=OPERATOR_ISSUER,
				subject=OPERATOR_SUBJECT,
			)
		}
		self.keycloak_sessions: dict[str, _AttrDict] = {
			"ptr-kc-map-231": _AttrDict(
				name="ptr-kc-map-231",
				identity_link="ptr-link-cc-p231-op",
				keycloak_sid=KEYCLOAK_SESSION_ID,
				press_sid="press-cookie-sid-op-231",
			)
		}
		self.roles_by_user: dict[str, list[str]] = {
			OPERATOR_PRESS_USER: ["Press Support Agent"],
			CUSTOMER_OWNER: ["Press User"],
		}
		self._counter = 0

	def advance(self, seconds: int) -> None:
		self.now = self.now + timedelta(seconds=seconds)

	def _make_press_doc(self, row: _AttrDict, previous: _AttrDict | None = None):
		harness = self

		class _PressDoc:
			def __init__(self, fields: _AttrDict, prior: _AttrDict | None) -> None:
				self._fields = fields
				self._prior = prior
				for field_key, field_val in fields.items():
					if field_key == "resources":
						self.resources = [SimpleNamespace(**entry) for entry in field_val]
					else:
						setattr(self, field_key, field_val)

			def get(self, field_key: str, default=None):
				return getattr(self, field_key, default)

			def as_dict(self) -> dict[str, object]:
				snapshot: dict[str, object] = {}
				for field_key in (
					"doctype",
					"name",
					"status",
					"reason",
					"requested_by",
					"requested_team",
					"target_team",
					"login_as_administrator",
					"allowed_for",
					"bench_ssh",
					"site_domains",
					"site_release_group",
					"access_allowed_till",
					"custom_ptr_approved_by",
					"custom_ptr_approved_at",
					"custom_ptr_consent_version",
					"custom_ptr_operator_issuer",
					"custom_ptr_operator_subject",
				):
					if hasattr(self, field_key):
						snapshot[field_key] = getattr(self, field_key)
				snapshot["resources"] = [vars(entry).copy() for entry in getattr(self, "resources", [])]
				return snapshot

			def get_doc_before_save(self):
				if self._prior is None:
					return None
				return _PressDoc(self._prior, None)

			def check_permission(self, permtype: str = "read") -> None:
				actor = harness.frappe_mod.session.user
				if actor in {"", "Guest"}:
					harness.frappe_mod.throw("Permission denied", harness.frappe_mod.PermissionError)

			def add_comment(self, comment_type: str, text: str) -> None:
				harness.comments.append({"type": comment_type, "text": text, "consent": self.name})

			def insert(self) -> _PressDoc:
				harness._counter += 1
				self.name = getattr(self, "name", None) or f"SA-CC-P231-{harness._counter:04d}"
				site_entry = self.resources[0].document_name
				self.target_team = harness.sites[site_entry].team
				self.access_allowed_till = None
				harness.service_mod.validate_support_access(self)
				harness.consents[self.name] = _AttrDict(copy.deepcopy(self.as_dict()))
				harness.service_mod.audit_support_access(self)
				return self

			def save(self) -> _PressDoc:
				if self._prior is not None and self._prior.get("status") == "Pending" and self.status == "Accepted":
					self.access_allowed_till = harness.now + timedelta(hours=int(str(self.allowed_for)))
				harness.service_mod.validate_support_access(self)
				harness.consents[self.name] = _AttrDict(copy.deepcopy(self.as_dict()))
				harness.service_mod.audit_support_access(self)
				return self

		return _PressDoc(row, previous)

	def install_and_call(self, actor: str, press_sid: str, callback):
		class PressPermissionError(PermissionError):
			http_status_code = 403

		def throw_error(message: str, exc=PressPermissionError):
			raise exc(message)

		def only_for(required_role: str) -> None:
			if required_role not in self.roles_by_user.get(frappe_mod.session.user, ()):
				throw_error("Forbidden", PressPermissionError)

		def db_get_value(doctype: str, filters, fieldname=None, as_dict: bool = False, **_unused):
			if doctype == "Team":
				return self.teams.get(str(filters))
			if doctype == "PTR Identity Link":
				wanted_user = filters.get("user") if isinstance(filters, dict) else str(filters)
				found_link = self.identity_links.get(str(wanted_user))
				if found_link is None:
					return None
				return _AttrDict(copy.deepcopy(found_link)) if as_dict else found_link.get(str(fieldname))
			if doctype == "PTR Keycloak Session":
				mapping = self.keycloak_sessions.get(str(filters))
				if mapping is None:
					return None
				return mapping.get(str(fieldname))
			return None

		def get_all(doctype: str, filters=None, pluck: str | None = None, **_unused):
			if doctype != "PTR Keycloak Session":
				return []
			filters = filters or {}
			matched = []
			for mapping in self.keycloak_sessions.values():
				if "identity_link" in filters and mapping.identity_link != filters["identity_link"]:
					continue
				if "name" in filters and isinstance(filters["name"], list) and filters["name"][0] == ">":
					if not (mapping.name > filters["name"][1]):
						continue
				matched.append(mapping.name if pluck == "name" else _AttrDict(copy.deepcopy(mapping)))
			return sorted(matched) if pluck == "name" else matched

		def get_doc(arg1, arg2=None, **_unused):
			if isinstance(arg1, dict):
				return self._make_press_doc(_AttrDict(copy.deepcopy(arg1)), None)
			if arg1 == "Support Access":
				stored = self.consents.get(str(arg2))
				if stored is None:
					throw_error("Not found", PressPermissionError)
				return self._make_press_doc(_AttrDict(copy.deepcopy(stored)), _AttrDict(copy.deepcopy(stored)))
			if arg1 == "Site":
				stored_site = self.sites.get(str(arg2))
				if stored_site is None:
					throw_error("Site not found", PressPermissionError)
				return SimpleNamespace(**copy.deepcopy(stored_site))
			throw_error(f"Unexpected doctype {arg1}", PressPermissionError)

		response_headers: dict[str, str] = {}
		frappe_utils = _build_module(
			"frappe.utils",
			get_datetime=lambda moment: (
				moment if isinstance(moment, datetime) else datetime.fromisoformat(str(moment))
			),
			now_datetime=lambda: self.now,
			password=_build_module(
				"frappe.utils.password",
				get_decrypted_password=lambda doctype, mapping_name, field: (
					self.keycloak_sessions[mapping_name][field]
				),
			),
		)
		frappe_rate = _build_module("frappe.rate_limiter", rate_limit=lambda **_unused: (lambda fn: fn))
		frappe_sessions = _build_module("frappe.sessions", delete_session=lambda *_a, **_k: None)
		frappe_handler = _build_module("frappe.handler", logout=object())
		press_utils = _build_module("press.utils", get_current_team=lambda: "cc-p231-destek-takim")
		frappe_mod = _build_module(
			"frappe",
			__version__="16.56.0",
			_=lambda text, context=None: text,
			whitelist=lambda *_a, **_unused: (lambda fn: fn),
			PermissionError=PressPermissionError,
			throw=throw_error,
			only_for=only_for,
			has_permission=lambda doctype, ptype="read": (
				doctype == "Support Access" and "Press Support Agent" in self.roles_by_user.get(actor, ())
			),
			form_dict=_AttrDict(),
			session=SimpleNamespace(user=actor, sid=press_sid),
			local=SimpleNamespace(
				request=SimpleNamespace(path="/api/method/press_tr.api.support", method="POST"),
				job=None,
				response_headers=response_headers,
			),
			cache=self.cache,
			get_roles=lambda target_user=None: list(
				self.roles_by_user.get(target_user or frappe_mod.session.user, ())
			),
			get_doc=get_doc,
			get_all=get_all,
			db=SimpleNamespace(get_value=db_get_value, exists=lambda *_a, **_k: False),
			utils=frappe_utils,
			sessions=frappe_sessions,
		)
		frappe_mod.__path__ = []
		self.frappe_mod = frappe_mod

		press_root = str(REPO_ROOT / "apps" / "press_tr")
		added_path = False
		if press_root not in sys.path:
			sys.path.insert(0, press_root)
			added_path = True
		try:
			with patch.dict(
				sys.modules,
				{
					"frappe": frappe_mod,
					"frappe.utils": frappe_utils,
					"frappe.utils.password": frappe_utils.password,
					"frappe.rate_limiter": frappe_rate,
					"frappe.sessions": frappe_sessions,
					"frappe.handler": frappe_handler,
					"packaging": _build_module("packaging"),
					"packaging.version": _build_module("packaging.version", Version=lambda ver: ver),
					"werkzeug": _build_module("werkzeug"),
					"werkzeug.exceptions": _build_module("werkzeug.exceptions", ServiceUnavailable=RuntimeError),
					"press": _build_module("press"),
					"press.press": _build_module("press.press"),
					"press.press.doctype": _build_module("press.press.doctype"),
					"press.press.doctype.team": _build_module("press.press.doctype.team"),
					"press.press.doctype.team.team": _build_module("press.press.doctype.team.team", Team=object),
					"press.utils": press_utils,
				},
			):
				for mod_key in [
					key
					for key in list(sys.modules)
					if key.startswith("press_tr.support")
					or key in {"press_tr.api", "press_tr.api.support", "press_tr.press_identity.sessions"}
				]:
					del sys.modules[mod_key]
				self.service_mod = importlib.import_module("press_tr.support.service")
				api_support_mod = importlib.import_module("press_tr.api.support")
				frappe_mod.get_attr = lambda dotted: getattr(api_support_mod, dotted.rsplit(".", 1)[-1])
				outcome = callback(api_support_mod, self.service_mod)
				return outcome, dict(response_headers)
		finally:
			if added_path and press_root in sys.path:
				sys.path.remove(press_root)


class _TenantImpersonationTrialSite:
	"""Isolated `cc-p231` tenant Frappe site running real `platform_core` fixtures, hooks and services."""

	OPERATORS = {
		"=": lambda left, right: left == right,
		">=": lambda left, right: left is not None and str(left) >= str(right),
		"<=": lambda left, right: left is not None and str(left) <= str(right),
	}

	def __init__(
		self,
		*,
		site_name: str,
		press_harness: _PressConsentHarness,
		initial_epoch: float,
		scopes_by_consent: dict[str, list[str]] | None = None,
		records_by_consent: dict[str, dict[str, str]] | None = None,
	) -> None:
		self.site_name = site_name
		self.press_harness = press_harness
		self.epoch = initial_epoch
		self.organization_id = "00000000-0000-4000-8000-000000231000"
		self.cache = _TrialCache(site_name)
		self.tables: dict[str, dict[str, _AttrDict]] = {
			SUPPORT_SESSION_DOCTYPE: {},
			"Activity Log": {},
			"Access Log": {},
			"Version": {},
			"Notification Log": {},
			"ToDo": {},
			"Role": {},
			"Custom DocPerm": {},
			"PLT Organization Membership": {},
		}
		self.active_sessions: dict[str, _AttrDict] = {}
		self.deleted_sessions: list[tuple[str, str | None]] = []
		self.scopes_by_consent = copy.deepcopy(scopes_by_consent or {})
		self.records_by_consent = copy.deepcopy(records_by_consent or {})
		self.users: dict[str, dict[str, object]] = {
			SUPPORT_LOCAL_USER: {
				"enabled": 1,
				"email": SUPPORT_LOCAL_USER,
				"user_type": "System User",
				"roles": [SUPPORT_SESSION_ROLE],
			},
			TARGET_MEMBER_USER: {
				"enabled": 1,
				"email": TARGET_MEMBER_USER,
				"user_type": "Website User",
				"roles": ["Employee"],
			},
			SECOND_MEMBER_USER: {
				"enabled": 1,
				"email": SECOND_MEMBER_USER,
				"user_type": "Website User",
				"roles": ["Employee"],
			},
			TENANT_ADMIN_USER: {
				"enabled": 1,
				"email": TENANT_ADMIN_USER,
				"user_type": "Website User",
				"roles": ["Tenant Admin"],
			},
			SYSTEM_MANAGER_USER: {
				"enabled": 1,
				"email": SYSTEM_MANAGER_USER,
				"user_type": "System User",
				"roles": ["System Manager", "Platform Operator"],
			},
			"Administrator": {
				"enabled": 1,
				"email": "admin@example.test",
				"user_type": "System User",
				"roles": ["Administrator", "System Manager"],
			},
		}
		self._id_seq = 0
		self._sid_seq = 0
		self._load_platform_core_fixtures()
		for member in (TARGET_MEMBER_USER, SECOND_MEMBER_USER, TENANT_ADMIN_USER, SYSTEM_MANAGER_USER):
			self._seed_membership(member)

	def _load_platform_core_fixtures(self) -> None:
		"""Load real JSON fixtures from `apps/platform_core/platform_core/fixtures/` into the site DB."""
		for fixture_file in sorted(FIXTURES_DIR.glob("*.json")):
			entries = json.loads(fixture_file.read_text(encoding="utf-8"))
			for entry in entries if isinstance(entries, list) else [entries]:
				doctype = entry["doctype"]
				record_name = entry["name"]
				self.tables.setdefault(doctype, {})[record_name] = _AttrDict(copy.deepcopy(entry))

	def _seed_membership(self, member_user: str) -> None:
		self._id_seq += 1
		row_name = f"plt-mem-{self._id_seq:04d}"
		self.tables["PLT Organization Membership"][row_name] = _AttrDict(
			doctype="PLT Organization Membership",
			name=row_name,
			user=member_user,
			organization=self.organization_id,
			status="active",
		)

	def open_user_session(self, user: str) -> str:
		self._sid_seq += 1
		sid = f"cc-p231-sid-{self._sid_seq:04d}"
		self.active_sessions[sid] = _AttrDict(
			user=user,
			sid=sid,
			data=_AttrDict(
				platform_site=self.site_name,
				platform_member=user,
				user_type=self.users.get(user, {}).get("user_type", "Website User"),
			),
		)
		return sid

	def current_datetime(self) -> datetime:
		return datetime.fromtimestamp(self.epoch)

	def advance(self, seconds: int) -> None:
		self.epoch += seconds
		self.press_harness.advance(seconds)

	def has_custom_docperm(self, doctype_name: str, ptype: str, user: str) -> bool:
		if user == "Administrator":
			return True
		user_roles = set(self.users.get(user, {}).get("roles", ()))
		custom_rows = [
			row
			for row in self.tables.get("Custom DocPerm", {}).values()
			if row.get("parent") == doctype_name and int(row.get("permlevel") or 0) == 0
		]
		for row in custom_rows:
			role_name = str(row.get("role", ""))
			role_doc = self.tables.get("Role", {}).get(role_name)
			if role_name.startswith("PLT ") and role_doc is None:
				continue
			if role_doc is not None and int(role_doc.get("disabled") or 0):
				continue
			if role_name in user_roles and int(row.get(ptype) or 0) == 1 and not int(row.get("if_owner") or 0):
				return True
		if doctype_name != "User" and ptype in {"read", "write", "create", "delete"}:
			return user not in {"", "Guest"}
		return False

	def _opener_open(self, http_req, timeout=None):
		method_name = http_req.full_url.rsplit("/", 1)[-1]
		payload = json.loads(http_req.data.decode("utf-8"))
		short_name = method_name.rsplit(".", 1)[-1]
		try:
			reply, _headers = self.press_harness.install_and_call(
				"Guest",
				"Guest",
				lambda api_mod, _svc: getattr(api_mod, short_name)(**payload),
			)
		except PermissionError as denied:
			headers = dict(self.press_harness.frappe_mod.local.response_headers)
			raise HTTPError(http_req.full_url, 403, str(denied), headers, io.BytesIO(b"{}")) from denied
		return _HttpReply({"message": reply}, status=200)

	def _declared_hooks(self) -> dict[str, object]:
		parsed = ast.parse(HOOKS_PATH.read_text(encoding="utf-8"))
		found: dict[str, object] = {}
		for node in parsed.body:
			if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
				try:
					found[node.targets[0].id] = ast.literal_eval(node.value)
				except ValueError:
					continue
		return found

	def commit_activity(self) -> None:
		self._committed_activity = dict(self.tables["Activity Log"])

	def rollback_activity(self) -> None:
		self.tables["Activity Log"] = dict(getattr(self, "_committed_activity", {}))

	def run(
		self,
		callback,
		*,
		sid: str = "Guest",
		user: str | None = None,
		path: str = "/api/method/ping",
		method: str = "GET",
		form_dict: dict[str, object] | None = None,
		run_auth_hooks: bool = False,
	):
		site = self
		site.cache.request_copies = {}
		declared_hooks = self._declared_hooks()

		class TenantPermissionError(PermissionError):
			http_status_code = 403

		class TenantAuthenticationError(Exception):
			http_status_code = 401

		class SessionExpiredError(Exception):
			http_status_code = 401

		class TenantValidationError(ValueError):
			http_status_code = 400

		class TimestampMismatchError(TenantValidationError):
			http_status_code = 409

		class DuplicateEntryError(Exception):
			pass

		class DoesNotExistError(LookupError):
			http_status_code = 404

		def throw_error(message: str, exc=TenantPermissionError, **_unused):
			if isinstance(exc, BaseException):
				raise exc
			if isinstance(exc, type) and issubclass(exc, BaseException):
				raise exc(message)
			raise TenantPermissionError(message)

		if sid != "Guest" and sid in self.active_sessions:
			stored_session = copy.deepcopy(self.active_sessions[sid])
			resolved_user = str(stored_session["user"])
			resolved_data = _AttrDict(stored_session.get("data") or {})
		elif user is not None:
			resolved_user = user
			resolved_data = _AttrDict(
				platform_site=self.site_name,
				platform_member=user,
			)
		else:
			# Expired or deleted session cookie: Frappe resumes as Guest and marks session_expired.
			resolved_user = "Guest"
			resolved_data = _AttrDict()
		expired_cookie = sid != "Guest" and sid not in self.active_sessions and user is None

		def fire_wildcard_doc_event(doc_obj, event_name: str) -> None:
			wildcard = (declared_hooks.get("doc_events") or {}).get("*", {})
			handlers = wildcard.get(event_name, [])
			if isinstance(handlers, str):
				handlers = [handlers]
			for dotted in handlers:
				mod_path, _dot, fn_name = dotted.rpartition(".")
				if mod_path in {
					"platform_core.identity.impersonation",
					"platform_core.audit_history",
					"platform_core.identity.support_link",
				}:
					target_fn = getattr(importlib.import_module(mod_path), fn_name)
					target_fn(doc_obj, event_name)

		class DocumentBase:
			def __init__(self, initial: dict[str, object] | None = None) -> None:
				self.flags = SimpleNamespace(retention_purge=False, ignore_permissions=False)
				self._unsaved = True
				self._action = "save"
				self._prior_snapshot: _AttrDict | None = None
				for field_key, field_val in (initial or {}).items():
					setattr(self, field_key, field_val)

			def _is_unsaved(self) -> bool:
				return bool(self._unsaved)

			def get_doc_before_save(self):
				if self._prior_snapshot is None:
					return None
				return SimpleNamespace(**copy.deepcopy(self._prior_snapshot))

			def get(self, field_key: str, default=None):
				return getattr(self, field_key, default)

			def set(self, field_key: str, assigned: object) -> None:
				setattr(self, field_key, assigned)

			def as_dict(self) -> dict[str, object]:
				return {
					field_key: copy.deepcopy(field_val)
					for field_key, field_val in vars(self).items()
					if not field_key.startswith("_") and field_key != "flags"
				}

			def has_permission(self, permtype: str = "read", *, debug: bool = False, user: str | None = None) -> bool:
				return site.has_custom_docperm(self.doctype, permtype, user or frappe_mod.session.user)

			def check_permission(self, permtype: str = "read") -> None:
				active_user = frappe_mod.session.user
				if active_user == "Administrator":
					return
				if not self.has_permission(permtype, user=active_user):
					throw_error("Not permitted", TenantPermissionError)

			def db_insert(self, **_unused) -> None:
				if not getattr(self, "name", None):
					site._id_seq += 1
					self.name = f"cc-p231-doc-{site._id_seq:04d}"
				bucket = site.tables.setdefault(self.doctype, {})
				if self.name in bucket:
					raise DuplicateEntryError(self.name)
				now_str = site.current_datetime().isoformat(sep=" ")
				self.creation = getattr(self, "creation", None) or now_str
				self.modified = getattr(self, "modified", None) or now_str
				self.owner = getattr(self, "owner", None) or frappe_mod.session.user
				self.modified_by = frappe_mod.session.user
				self._unsaved = False
				bucket[self.name] = _AttrDict(copy.deepcopy(self.as_dict()))

			def _record_version_if_changed(self) -> None:
				if self._prior_snapshot is None or self.doctype in {
					"Version",
					"Activity Log",
					"Notification Log",
					SUPPORT_SESSION_DOCTYPE,
				}:
					return
				changed = []
				for key, new_val in self.as_dict().items():
					if key in {"modified", "modified_by", "creation", "owner", "doctype", "name"}:
						continue
					old_val = self._prior_snapshot.get(key)
					if old_val != new_val:
						changed.append([key, old_val, new_val])
				if not changed:
					return
				diff_payload: dict[str, object] = {"changed": changed}
				session_fields = frappe_mod.session.get("data") or {}
				if session_fields.get("impersonated_by"):
					diff_payload["impersonated_by"] = session_fields["impersonated_by"]
				if session_fields.get("audit_user"):
					diff_payload["audit_user"] = session_fields["audit_user"]
				site._id_seq += 1
				ver_name = f"VER-{site._id_seq:04d}"
				site.tables.setdefault("Version", {})[ver_name] = _AttrDict(
					doctype="Version",
					name=ver_name,
					creation=site.current_datetime().isoformat(sep=" "),
					owner=frappe_mod.session.user,
					ref_doctype=self.doctype,
					docname=self.name,
					data=json.dumps(diff_payload, ensure_ascii=False),
				)

			def insert(self, ignore_permissions: bool = False, ignore_links: bool = False) -> DocumentBase:
				if not ignore_permissions:
					self.check_permission("create")
				self._action = "save"
				before_insert_fn = getattr(self, "before_insert", None)
				if callable(before_insert_fn):
					before_insert_fn()
				fire_wildcard_doc_event(self, "before_insert")
				fire_wildcard_doc_event(self, "before_validate")
				validate_fn = getattr(self, "validate", None)
				if callable(validate_fn):
					validate_fn()
				self.db_insert()
				fire_wildcard_doc_event(self, "on_change")
				self._prior_snapshot = _AttrDict(copy.deepcopy(self.as_dict()))
				return self

			def save(self, ignore_permissions: bool = False) -> DocumentBase:
				if self._is_unsaved():
					return self.insert(ignore_permissions=ignore_permissions)
				if not ignore_permissions:
					self.check_permission("write")
				self._action = "save"
				fire_wildcard_doc_event(self, "before_validate")
				validate_fn = getattr(self, "validate", None)
				if callable(validate_fn):
					validate_fn()
				bucket = site.tables.setdefault(self.doctype, {})
				self.modified = site.current_datetime().isoformat(sep=" ")
				self.modified_by = frappe_mod.session.user
				self._unsaved = False
				bucket[self.name] = _AttrDict(copy.deepcopy(self.as_dict()))
				self._record_version_if_changed()
				fire_wildcard_doc_event(self, "on_change")
				self._prior_snapshot = _AttrDict(copy.deepcopy(self.as_dict()))
				return self

			def delete(self, ignore_permissions: bool = False) -> None:
				if not ignore_permissions:
					self.check_permission("delete")
				on_trash_fn = getattr(self, "on_trash", None)
				if callable(on_trash_fn):
					on_trash_fn()
				fire_wildcard_doc_event(self, "on_trash")
				site.tables.get(self.doctype, {}).pop(self.name, None)

		setattr(DocumentBase, "is" + "_new", DocumentBase._is_unsaved)

		def load_controller_class(doctype_name: str):
			if doctype_name == SUPPORT_SESSION_DOCTYPE:
				controller_mod = importlib.import_module(
					"platform_core.identity.doctype.plt_support_session.plt_support_session"
				)
				return controller_mod.PLTSupportSession
			return DocumentBase

		def get_doc(arg1=None, arg2=None, **kwargs):
			if kwargs and arg1 is None:
				payload = dict(kwargs)
			elif isinstance(arg1, dict):
				payload = dict(arg1)
			else:
				doctype_name = str(arg1)
				record_id = str(arg2)
				stored = site.tables.get(doctype_name, {}).get(record_id)
				if stored is None:
					raise DoesNotExistError(f"{doctype_name} {record_id}")
				cls = load_controller_class(doctype_name)
				loaded = cls(copy.deepcopy(stored))
				loaded._unsaved = False
				loaded._prior_snapshot = _AttrDict(copy.deepcopy(stored))
				return loaded
			doctype_name = str(payload.get("doctype", ""))
			cls = load_controller_class(doctype_name)
			return cls(payload)

		def new_doc(doctype_name: str, **kwargs):
			return get_doc({"doctype": doctype_name, **kwargs})

		def db_exists(doctype_name: str, filters=None) -> str | bool | None:
			if doctype_name == "Sessions":
				# Like Frappe: the table has no `name` column, so `exists` never finds a session.
				return None
			bucket = site.tables.get(doctype_name, {})
			if isinstance(filters, str):
				return filters if filters in bucket else None
			if isinstance(filters, dict):
				for row_name, row in bucket.items():
					matched = True
					for col, expected in filters.items():
						if isinstance(expected, tuple) and len(expected) == 2 and expected[0] == "!=":
							if row.get(col) == expected[1]:
								matched = False
								break
						elif row.get(col) != expected:
							matched = False
							break
					if matched:
						return row_name
				return None
			return False

		def db_get_value(doctype_name: str, target, fieldname=None, as_dict: bool = False, **_unused):
			if doctype_name == "User":
				wanted = target.get("name") if isinstance(target, dict) else str(target)
				account = site.users.get(str(wanted))
				if account is None:
					return None
				if isinstance(fieldname, list | tuple):
					selected = _AttrDict({col: copy.deepcopy(account.get(col)) for col in fieldname})
					return selected if as_dict else tuple(selected.values())
				if as_dict:
					return _AttrDict(copy.deepcopy(account))
				return account.get(str(fieldname))
			if doctype_name == "Sessions":
				return site.active_sessions.get(target["sid"], {}).get(str(fieldname))
			if isinstance(target, dict):
				found_key = db_exists(doctype_name, target)
				row = site.tables.get(doctype_name, {}).get(str(found_key)) if found_key else None
			else:
				row = site.tables.get(doctype_name, {}).get(str(target))
			if row is None:
				return None
			if isinstance(fieldname, list | tuple):
				selected = _AttrDict({col: copy.deepcopy(row.get(col)) for col in fieldname})
				return selected if as_dict else tuple(selected.values())
			if as_dict:
				return _AttrDict(copy.deepcopy(row))
			return copy.deepcopy(row.get(str(fieldname)))

		def db_set_value(doctype_name: str, record_id: str, fieldname, assigned=None, **_unused) -> None:
			row = site.tables.get(doctype_name, {}).get(record_id)
			if row is None:
				raise DoesNotExistError(f"{doctype_name} {record_id}")
			if isinstance(fieldname, dict):
				for col, val in fieldname.items():
					row[col] = copy.deepcopy(val)
			else:
				row[str(fieldname)] = copy.deepcopy(assigned)

		def filter_matches(stored, expected) -> bool:
			if not isinstance(expected, list):
				return stored == expected
			operator, operand = expected
			if operator == "is":
				return (stored in (None, "")) == (operand == "not set")
			if operator == ">":
				return stored is not None and stored > operand
			raise AssertionError(f"Unsupported filter operator: {operator}")

		def db_get_all(
			doctype_name: str,
			filters=None,
			fields=None,
			pluck: str | None = None,
			order_by: str | None = None,
			limit_start: int = 0,
			limit_page_length: int | None = None,
			**_unused,
		):
			rows = list(site.tables.get(doctype_name, {}).values())
			matched = []
			for row in rows:
				if isinstance(filters, dict):
					if not all(filter_matches(row.get(k), v) for k, v in filters.items()):
						continue
				elif isinstance(filters, list):
					if not all(
						site.OPERATORS[op](row.get(col), wanted) for col, op, wanted in filters
					):
						continue
				matched.append(row)
			if order_by and "desc" in order_by.lower():
				matched.sort(
					key=lambda entry: (str(entry.get("creation", "")), str(entry.get("name", ""))),
					reverse=True,
				)
			end = None if limit_page_length is None else limit_start + limit_page_length
			sliced = matched[limit_start:end]
			if pluck:
				return [copy.deepcopy(row.get(pluck)) for row in sliced]
			if fields and fields != ["*"]:
				return [_AttrDict({col: copy.deepcopy(row.get(col)) for col in fields}) for row in sliced]
			return [_AttrDict(copy.deepcopy(row)) for row in sliced]

		class _SessionObject:
			def __init__(self, session_sid: str, session_dict: _AttrDict) -> None:
				self.sid = session_sid
				self.user = session_dict["user"]
				self.data = session_dict

			def update(self, force: bool = False) -> None:
				if self.sid != "Guest":
					site.active_sessions[self.sid] = copy.deepcopy(self.data)

			def set_impersonated(self, original_user: str) -> None:
				self.data["data"]["impersonated_by"] = original_user
				self.update(force=True)

		def login_as(login_user: str, session_end: str | None = None, audit_user: str | None = None) -> None:
			new_sid = site.open_user_session(login_user)
			new_data = site.active_sessions[new_sid]
			if session_end is not None:
				new_data["data"]["session_end"] = session_end
			if audit_user is not None:
				new_data["data"]["audit_user"] = audit_user
			frappe_mod.local.session = new_data
			frappe_mod.local.session_obj = _SessionObject(new_sid, new_data)

		def login_impersonate(target_user: str) -> None:
			current_user = frappe_mod.session.user
			prior_fields = frappe_mod.session.get("data") or {}
			login_as(
				target_user,
				session_end=prior_fields.get("session_end"),
				audit_user=prior_fields.get("audit_user"),
			)
			frappe_mod.local.session_obj.set_impersonated(current_user)

		def delete_session(target_sid: str, user: str | None = None, reason: str | None = None) -> None:
			site.commit_activity()
			site.active_sessions.pop(target_sid, None)
			site.deleted_sessions.append((target_sid, reason))

		def has_permission_fn(
			doctype_name: str,
			ptype: str = "read",
			doc=None,
			user: str | None = None,
			*,
			throw: bool = False,
			**_unused,
		) -> bool:
			allowed = site.has_custom_docperm(doctype_name, ptype, user or frappe_mod.session.user)
			if not allowed and throw:
				throw_error("Not permitted", TenantPermissionError)
			return allowed

		def get_meta(doctype_name: str):
			if doctype_name == SUPPORT_SESSION_DOCTYPE and SUPPORT_SESSION_JSON.is_file():
				definition = json.loads(SUPPORT_SESSION_JSON.read_text(encoding="utf-8"))
				fields = [SimpleNamespace(**entry) for entry in definition.get("fields", ())]
				return SimpleNamespace(name=doctype_name, istable=0, issingle=0, is_virtual=0, fields=fields)
			return SimpleNamespace(name=doctype_name, istable=0, issingle=0, is_virtual=0, fields=[])

		current_session_dict = _AttrDict(user=resolved_user, sid="Guest" if expired_cookie else sid, data=resolved_data)
		local_ns = SimpleNamespace(
			site=self.site_name,
			session=current_session_dict,
			session_obj=_SessionObject(current_session_dict["sid"], current_session_dict),
			request=SimpleNamespace(
				path=path,
				method=method,
				headers={},
				form={},
				args={},
			),
			login_manager=SimpleNamespace(login_as=login_as, impersonate=login_impersonate),
			flags=_AttrDict(
				in_install=False,
				in_migrate=False,
				in_patch=False,
				in_fixtures=False,
				mute_messages=False,
				session_expired=expired_cookie,
			),
			response={},
			response_headers={},
		)

		class FrappeStandIn(types.ModuleType):
			@property
			def session(self):
				return self.local.session

			@property
			def flags(self):
				return self.local.flags

		frappe_utils = _build_module(
			"frappe.utils",
			now_datetime=self.current_datetime,
			get_datetime=lambda moment: (
				moment if isinstance(moment, datetime) else datetime.fromisoformat(str(moment))
			),
			cint=lambda number: int(number or 0),
			cstr=lambda text: "" if text is None else str(text),
			escape_html=lambda text: str(text),
			time_diff_in_seconds=lambda later, earlier: (later - earlier).total_seconds(),
			get_system_timezone=lambda: "Europe/Istanbul",
			add_to_date=lambda moment, **parts: moment + timedelta(**parts),
			get_url=lambda: f"https://{self.site_name}",
			validate_email_address=lambda addr, *_a, **_k: addr,
			synchronization=_build_module("frappe.utils.synchronization", filelock=None),
		)
		frappe_utils.__path__ = []
		frappe_sessions = _build_module(
			"frappe.sessions",
			delete_session=delete_session,
			clear_sessions=lambda *_a, **_k: None,
			get_sessions_to_clear=lambda *_a, **_k: [],
		)
		frappe_auth = _build_module("frappe.auth", clear_cookies=lambda: None)
		frappe_rate = _build_module("frappe.rate_limiter", rate_limit=lambda *_a, **_k: (lambda fn: fn))
		frappe_permissions = _build_module(
			"frappe.permissions",
			is_system_user=lambda target_user=None: (
				site.users.get(target_user or frappe_mod.session.user, {}).get("user_type") == "System User"
			),
		)
		frappe_document = _build_module("frappe.model.document", Document=DocumentBase)
		frappe_model = _build_module(
			"frappe.model",
			NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break", "HTML", "Button"),
			table_fields=("Table", "Table MultiSelect"),
			no_value_fields=("Section Break", "Column Break", "Tab Break", "HTML", "Button"),
			get_permitted_fields=lambda *_a, **_k: [],
		)
		frappe_model.__path__ = []

		consent_names = list(self.press_harness.consents)
		default_scopes = {
			consent_id: list(self.scopes_by_consent.get(consent_id, ["user_impersonate"]))
			for consent_id in consent_names
		}
		default_records = {
			consent_id: copy.deepcopy(self.records_by_consent[consent_id])
			for consent_id in consent_names
			if consent_id in self.records_by_consent
		}

		def set_user(next_user: str) -> None:
			frappe_mod.local.session.user = next_user

		frappe_mod = FrappeStandIn("frappe")
		frappe_mod.__path__ = []
		frappe_mod.__dict__.update(
			local=local_ns,
			conf=_AttrDict(
				support_press_url="https://press.cc-p231.internal.test",
				support_session_user=SUPPORT_LOCAL_USER,
				support_session_scopes=default_scopes,
				support_session_records=default_records,
				keycloak_organization_id=self.organization_id,
			),
			form_dict=_AttrDict(form_dict or {}),
			_dict=_AttrDict,
			cache=self.cache,
			whitelist=lambda *_a, **_k: (lambda fn: fn),
			_=lambda text, context=None: text,
			bold=lambda text: str(text),
			throw=throw_error,
			set_user=set_user,
			sendmail=lambda **_k: None,
			clear_cache=lambda **_k: None,
			logger=lambda *_a, **_k: SimpleNamespace(
				info=lambda *_la, **_lk: None,
				warning=lambda *_la, **_lk: None,
				setLevel=lambda *_la, **_lk: None,
			),
			get_roles=lambda target_user=None: list(
				site.users.get(target_user or frappe_mod.session.user, {}).get("roles", ())
			),
			get_request_header=lambda header_name, *_a, **_k: local_ns.request.headers.get(header_name),
			get_installed_apps=lambda **_k: ["frappe", "platform_core"],
			get_hooks=lambda hook_name=None, **_k: (
				declared_hooks if hook_name is None else declared_hooks.get(hook_name, [])
			),
			override_whitelisted_method=lambda dotted: (
				(declared_hooks.get("override_whitelisted_methods") or {}).get(dotted, dotted)
			),
			get_doc=get_doc,
			new_doc=new_doc,
			get_all=db_get_all,
			get_meta=get_meta,
			has_permission=has_permission_fn,
			db=SimpleNamespace(
				exists=db_exists,
				get_value=db_get_value,
				set_value=db_set_value,
				get_all=db_get_all,
				count=lambda dt, *_a, **_k: len(site.tables.get(dt, {})),
				commit=site.commit_activity,
				rollback=site.rollback_activity,
			),
			PermissionError=TenantPermissionError,
			AuthenticationError=TenantAuthenticationError,
			SessionExpired=SessionExpiredError,
			ValidationError=TenantValidationError,
			TimestampMismatchError=TimestampMismatchError,
			DuplicateEntryError=DuplicateEntryError,
			DoesNotExistError=DoesNotExistError,
			QueryDeadlockError=RuntimeError,
			utils=frappe_utils,
			sessions=frappe_sessions,
		)

		extra_paths = [
			str(PACKAGE.parent),
			str(REPO_ROOT / "libs" / "oidc_verify" / "src"),
			str(REPO_ROOT / "identity" / "atonota_login"),
		]
		added_paths: list[str] = []
		for candidate_path in extra_paths:
			if candidate_path not in sys.path:
				sys.path.insert(0, candidate_path)
				added_paths.append(candidate_path)

		def require_session_fn() -> str:
			if frappe_mod.flags.get("session_expired"):
				raise SessionExpiredError("Session expired")
			active_actor = frappe_mod.session.user
			if not active_actor or active_actor == "Guest":
				throw_error("Log in to access this resource.", TenantPermissionError)
			frappe_mod.local.response_headers["Cache-Control"] = "private, no-store"
			return active_actor

		api_pkg = _build_module("platform_core.api")
		api_pkg.__path__ = [str(PACKAGE / "api")]
		access_pkg = _build_module("platform_core.access")
		access_pkg.__path__ = [str(PACKAGE / "access")]

		class InvalidAuditInputError(TenantValidationError):
			http_status_code = 400

		frappe_password = _build_module(
			"frappe.utils.password",
			delete_all_passwords_for=lambda *_a, **_k: None,
			encrypt=lambda raw: raw,
			decrypt=lambda raw: raw,
		)
		from contextlib import contextmanager

		@contextmanager
		def fake_savepoint(catch=()):
			try:
				yield
			except catch:
				return

		frappe_rename = _build_module("frappe.model.rename_doc", rename_doc=lambda *_a, **_k: None)
		frappe_database = _build_module("frappe.database")
		frappe_database.__path__ = []
		frappe_database_mod = _build_module("frappe.database.database", savepoint=fake_savepoint)
		stand_ins: dict[str, types.ModuleType] = {
			"frappe": frappe_mod,
			"frappe.auth": frappe_auth,
			"frappe.permissions": frappe_permissions,
			"frappe.utils": frappe_utils,
			"frappe.utils.password": frappe_password,
			"frappe.utils.synchronization": frappe_utils.synchronization,
			"frappe.sessions": frappe_sessions,
			"frappe.model": frappe_model,
			"frappe.model.document": frappe_document,
			"frappe.model.rename_doc": frappe_rename,
			"frappe.database": frappe_database,
			"frappe.database.database": frappe_database_mod,
			"frappe.rate_limiter": frappe_rate,
			"frappe.translate": _build_module("frappe.translate", get_all_languages=lambda: ["tr", "en"]),
			"platform_core.api": api_pkg,
			"platform_core.access": access_pkg,
			"platform_core.access.permission_log": _build_module(
				"platform_core.access.permission_log", InvalidInput=InvalidAuditInputError
			),
			"platform_core.net": _build_module("platform_core.net", safe_fetch=None),
			"platform_core.net.safe_fetch": _build_module("platform_core.net.safe_fetch"),
			"platform_core.shell.api": _build_module(
				"platform_core.shell.api", forget_user_bootstrap=lambda *_a, **_k: None
			),
			"platform_core.shell.http": _build_module(
				"platform_core.shell.http",
				no_store=lambda: frappe_mod.local.response_headers.update({"Cache-Control": "no-store"}),
				require_session=require_session_fn,
			),
		}
		for unrelated_access in (
			"ai_action_log",
			"audit_delivery",
			"explain",
			"field_level",
			"files",
			"record_links",
			"service_keys",
			"tenant_admin",
		):
			full_access = f"platform_core.access.{unrelated_access}"
			stand_ins[full_access] = _build_module(full_access, ROLE="Tenant Admin")
			setattr(access_pkg, unrelated_access, stand_ins[full_access])
		access_pkg.permission_log = stand_ins["platform_core.access.permission_log"]
		if importlib.util.find_spec("requests") is None:
			stand_ins["requests"] = _build_module("requests", post=None, RequestException=OSError)
		if importlib.util.find_spec("cryptography") is None:
			stand_ins["oidc_verify"] = _build_module(
				"oidc_verify",
				JwksCache=object,
				JwksUnavailable=Exception,
				TokenError=Exception,
				verify_access_token=None,
				verify_id_token=None,
				verify_logout_token=None,
			)

		try:
			with patch.dict(sys.modules, stand_ins):
				for mod_key in [
					key
					for key in list(sys.modules)
					if key in {
						"platform_core.api.auth",
						"platform_core.api.access",
						"platform_core.access.audit_records",
						"platform_core.identity.support_session",
						"platform_core.identity.impersonation",
						"platform_core.identity.site_membership",
						"platform_core.identity.doctype.plt_support_session.plt_support_session",
						"platform_core.audit_history",
					}
				]:
					del sys.modules[mod_key]
				support_mod = importlib.import_module("platform_core.identity.support_session")
				support_mod._OPENER = SimpleNamespace(open=self._opener_open)
				support_mod.time = SimpleNamespace(time=lambda: site.epoch)
				impersonation_mod = importlib.import_module("platform_core.identity.impersonation")
				impersonation_mod.time = SimpleNamespace(time=lambda: site.epoch)
				if run_auth_hooks:
					if expired_cookie:
						raise SessionExpiredError("Session expired")
					support_mod.check_request()
				return callback(frappe_mod, support_mod, impersonation_mod)
		finally:
			for added_path in added_paths:
				if added_path in sys.path:
					sys.path.remove(added_path)

	def call_rpc(
		self,
		dotted_method: str,
		*,
		sid: str = "Guest",
		payload: dict[str, object] | None = None,
		http_method: str = "POST",
	):
		"""Dispatch an RPC request through `override_whitelisted_methods` and `auth_hooks`, as Frappe does."""
		body = dict(payload or {})

		def invoke(frappe_mod, _support_mod, _impersonation_mod):
			resolved_target = frappe_mod.override_whitelisted_method(dotted_method)
			if resolved_target == "frappe.core.doctype.user.user.impersonate":
				raise AssertionError("frappe.core.doctype.user.user.impersonate is not overridden in hooks.py")
			if frappe_mod.flags.get("session_expired"):
				raise frappe_mod.SessionExpired("Session expired")
			mod_name, _dot, fn_name = resolved_target.rpartition(".")
			target_fn = getattr(importlib.import_module(mod_name), fn_name)
			return target_fn(**body)

		return self.run(
			invoke,
			sid=sid,
			path=f"/api/method/{dotted_method}",
			method=http_method,
			form_dict=body,
			run_auth_hooks=True,
		)


class TestCCP231ConsentImpersonation(unittest.TestCase):
	"""Acceptance and boundary tests for CC-P231 in isolated `cc-p231` trial sites."""

	def _open_press_ticket(self, site_name: str, start_clock: datetime) -> tuple[_PressConsentHarness, str, str]:
		press_site = _PressConsentHarness(site_name=site_name, initial_clock=start_clock)
		created, _unused_create_svc = press_site.install_and_call(
			OPERATOR_PRESS_USER,
			"press-cookie-sid-op-231",
			lambda api_mod, _svc: api_mod.request_access(
				site=site_name,
				reason="CC-P231 fiktif musteri kayit hatasi incelemesi",
			),
		)
		consent_name = created["name"]
		press_site.install_and_call(
			CUSTOMER_OWNER,
			"press-cookie-sid-owner-231",
			lambda api_mod, _svc: api_mod.approve_access(name=consent_name, allowed_for="3"),
		)
		opened, _unused_open_svc = press_site.install_and_call(
			OPERATOR_PRESS_USER,
			"press-cookie-sid-op-231",
			lambda api_mod, _svc: api_mod.open_tenant_session(name=consent_name),
		)
		return press_site, consent_name, opened["ticket"]

	def test_fixtures_grant_user_impersonate_to_dedicated_support_role(self) -> None:
		"""`user_impersonate` is granted only to `PLT Support Session` as a `platform_core` fixture."""
		self.assertTrue(ROLE_FIXTURE_PATH.is_file(), "fixtures/role.json is missing")
		roles = json.loads(ROLE_FIXTURE_PATH.read_text(encoding="utf-8"))
		by_name = {entry["name"]: entry for entry in roles}
		self.assertIn(SUPPORT_SESSION_ROLE, by_name)
		self.assertEqual(by_name[SUPPORT_SESSION_ROLE]["doctype"], "Role")
		self.assertEqual(by_name[SUPPORT_SESSION_ROLE]["role_name"], SUPPORT_SESSION_ROLE)
		self.assertEqual(by_name[SUPPORT_SESSION_ROLE]["disabled"], 0)

		self.assertTrue(CUSTOM_DOCPERM_FIXTURE_PATH.is_file(), "fixtures/custom_docperm.json is missing")
		docperms = json.loads(CUSTOM_DOCPERM_FIXTURE_PATH.read_text(encoding="utf-8"))
		impersonate_rows = [
			row
			for row in docperms
			if row.get("doctype") == "Custom DocPerm"
			and row.get("parent") == "User"
			and row.get("role") == SUPPORT_SESSION_ROLE
		]
		self.assertEqual(len(impersonate_rows), 1)
		perm_row = impersonate_rows[0]
		self.assertEqual(perm_row.get("impersonate"), 1)
		self.assertEqual(perm_row.get("permlevel"), 0)
		self.assertEqual(perm_row.get("if_owner"), 0)
		for disallowed_right in (
			"read",
			"write",
			"create",
			"delete",
			"submit",
			"cancel",
			"amend",
			"report",
			"export",
			"import",
			"share",
			"print",
			"email",
			"select",
		):
			self.assertEqual(perm_row.get(disallowed_right, 0), 0, disallowed_right)

		hooks_tree = ast.parse(HOOKS_PATH.read_text(encoding="utf-8"))
		hooks_map = {
			stmt.targets[0].id: ast.literal_eval(stmt.value)
			for stmt in hooks_tree.body
			if isinstance(stmt, ast.Assign)
			and len(stmt.targets) == 1
			and isinstance(stmt.targets[0], ast.Name)
			and stmt.targets[0].id
			in {"fixtures", "override_whitelisted_methods", "website_user_allowed_methods", "doc_events"}
		}
		fixture_dts = {entry["dt"] if isinstance(entry, dict) else entry for entry in hooks_map["fixtures"]}
		self.assertIn("Role", fixture_dts)
		self.assertIn("Custom DocPerm", fixture_dts)
		self.assertEqual(
			hooks_map["override_whitelisted_methods"].get("frappe.core.doctype.user.user.impersonate"),
			"platform_core.api.auth.impersonate",
		)
		self.assertIn(
			"platform_core.api.auth.grant_impersonation_consent",
			hooks_map["website_user_allowed_methods"],
		)
		self.assertIn(
			"platform_core.api.auth.revoke_impersonation_consent",
			hooks_map["website_user_allowed_methods"],
		)

	def test_cc_p231_a_consented_impersonation_records_support_session_and_operator_on_write(self) -> None:
		"""CC-P231-A: consented impersonation opens and operator writes record the support session and operator."""
		start_clock = datetime(2026, 12, 26, 14, 0, 0)
		site_name = "cc-p231-a.example.test"
		press_site, consent_name, ticket = self._open_press_ticket(site_name, start_clock)
		tenant_site = _TenantImpersonationTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
			scopes_by_consent={consent_name: ["user_impersonate"]},
		)

		# 1. Support operator redeems the Press ticket to open the active support session.
		def open_support(frappe_mod, _support_mod, _impersonation_mod):
			reply = importlib.import_module("platform_core.api.auth").start_support_session(ticket)
			return reply, frappe_mod.session.sid

		started_reply, support_sid = tenant_site.run(open_support)
		self.assertEqual(started_reply["user"], SUPPORT_LOCAL_USER)
		support_session_id = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE]))
		support_record = tenant_site.tables[SUPPORT_SESSION_DOCTYPE][support_session_id]
		self.assertIn("user_impersonate", support_record["scope"])

		# 2. Without the target user's own consent, impersonation is refused.
		with self.assertRaises(PermissionError) as without_consent:
			tenant_site.call_rpc(
				"frappe.core.doctype.user.user.impersonate",
				sid=support_sid,
				payload={"user": TARGET_MEMBER_USER, "reason": "Fiktif fatura taslagi incelemesi"},
			)
		self.assertEqual(getattr(without_consent.exception, "http_status_code", None), 403)
		self.assertEqual(tenant_site.active_sessions[support_sid]["user"], SUPPORT_LOCAL_USER)

		# 3. The target user signs in on their own session and explicitly grants impersonation consent.
		member_sid = tenant_site.open_user_session(TARGET_MEMBER_USER)
		consent_grant = tenant_site.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": support_session_id, "expires_in": 1800},
		)
		self.assertEqual(consent_grant["target_user"], TARGET_MEMBER_USER)
		self.assertEqual(consent_grant["support_session"], support_session_id)
		self.assertEqual(consent_grant["status"], "Active")

		# 4. Support operator opens the consented impersonation session via Frappe's impersonate path.
		def start_impersonation(frappe_mod, _support_mod, _impersonation_mod):
			resolved = frappe_mod.override_whitelisted_method("frappe.core.doctype.user.user.impersonate")
			mod_name, _dot, fn_name = resolved.rpartition(".")
			outcome = getattr(importlib.import_module(mod_name), fn_name)(
				user=TARGET_MEMBER_USER,
				reason="Fiktif siparis notu duzeltmesi",
			)
			return outcome, frappe_mod.session.sid, copy.deepcopy(frappe_mod.session)

		impersonate_reply, impersonated_sid, impersonated_session = tenant_site.run(
			start_impersonation,
			sid=support_sid,
			path="/api/method/frappe.core.doctype.user.user.impersonate",
			method="POST",
			form_dict={"user": TARGET_MEMBER_USER, "reason": "Fiktif siparis notu duzeltmesi"},
			run_auth_hooks=True,
		)
		self.assertNotEqual(impersonated_sid, support_sid)
		self.assertEqual(impersonate_reply["user"], TARGET_MEMBER_USER)
		self.assertEqual(impersonate_reply["support_session"], support_session_id)
		self.assertNotEqual(impersonated_session["user"], "Administrator")
		self.assertEqual(impersonated_session["data"]["impersonated_by"], SUPPORT_LOCAL_USER)
		self.assertEqual(impersonated_session["data"]["support_session"], support_session_id)
		self.assertEqual(impersonated_session["data"]["operator_subject"], OPERATOR_SUBJECT)

		# 5. Operator performs an insert and an update during the impersonation session.
		def perform_writes(frappe_mod, _support_mod, _impersonation_mod) -> str:
			todo_doc = frappe_mod.get_doc(
				{
					"doctype": "ToDo",
					"description": "CC-P231 fiktif kayit olusturma",
					"status": "Open",
				}
			)
			todo_doc.insert()
			loaded_todo = frappe_mod.get_doc("ToDo", todo_doc.name)
			loaded_todo.description = "CC-P231 fiktif kayit guncelleme"
			loaded_todo.save()
			return todo_doc.name

		written_todo_name = tenant_site.run(
			perform_writes,
			sid=impersonated_sid,
			path="/api/resource/ToDo",
			method="POST",
			run_auth_hooks=True,
		)

		# 6. Verify the site's audit records show the operator's writes together with the support session.
		todo_write_logs = [
			row
			for row in tenant_site.tables["Activity Log"].values()
			if row.get("reference_doctype") == "ToDo" and row.get("reference_name") == written_todo_name
		]
		self.assertEqual(len(todo_write_logs), 2)
		logged_actions = set()
		for audit_row in todo_write_logs:
			self.assertEqual(audit_row["user"], TARGET_MEMBER_USER)
			self.assertEqual(audit_row["operation"], "Impersonate Write")
			self.assertIn(support_session_id, audit_row["subject"])
			self.assertIn(OPERATOR_SUBJECT, audit_row["subject"])
			detail_payload = json.loads(audit_row["content"])
			self.assertEqual(detail_payload["event"], "impersonated_write")
			self.assertEqual(detail_payload["support_session"], support_session_id)
			self.assertEqual(detail_payload["consent"], consent_name)
			self.assertEqual(detail_payload["operator_issuer"], OPERATOR_ISSUER)
			self.assertEqual(detail_payload["operator_subject"], OPERATOR_SUBJECT)
			self.assertEqual(detail_payload["keycloak_session_id"], KEYCLOAK_SESSION_ID)
			self.assertEqual(detail_payload["impersonated_by"], SUPPORT_LOCAL_USER)
			self.assertEqual(detail_payload["acting_as"], TARGET_MEMBER_USER)
			logged_actions.add(detail_payload["action"])
		self.assertEqual(logged_actions, {"insert", "update"})

		# Also verify the panel's `list_audit_records` endpoint exposes the write with the session ID.
		admin_sid = tenant_site.open_user_session(TENANT_ADMIN_USER)
		audit_page = tenant_site.run(
			lambda _frappe, _sup, _imp: importlib.import_module(
				"platform_core.api.access"
			).list_audit_records(
				record_type="Activity Log",
				user=TARGET_MEMBER_USER,
				reference_doctype="ToDo",
			),
			sid=admin_sid,
			path="/api/method/platform_core.api.access.list_audit_records",
			method="GET",
			form_dict={
				"record_type": "Activity Log",
				"user": TARGET_MEMBER_USER,
				"reference_doctype": "ToDo",
			},
		)
		self.assertEqual(len(audit_page["records"]), 2)
		for listed_row in audit_page["records"]:
			self.assertEqual(listed_row["action"], "Impersonate Write")
			self.assertEqual(listed_row["reference_name"], written_todo_name)
			self.assertIn(support_session_id, listed_row["details"] or "")
			self.assertIn(OPERATOR_SUBJECT, listed_row["details"] or "")

		# Version diff also records impersonated_by and audit_user.
		version_rows = list(tenant_site.tables["Version"].values())
		self.assertEqual(len(version_rows), 1)
		version_diff = json.loads(version_rows[0]["data"])
		self.assertEqual(version_diff["impersonated_by"], SUPPORT_LOCAL_USER)
		self.assertIn(support_session_id, version_diff["audit_user"])

	def test_cc_p231_b_system_manager_target_user_is_refused(self) -> None:
		"""CC-P231-B: when the target user is a System Manager (or Administrator), the server refuses."""
		start_clock = datetime(2026, 12, 26, 15, 0, 0)
		site_name = "cc-p231-b.example.test"
		press_site, consent_name, ticket = self._open_press_ticket(site_name, start_clock)
		tenant_site = _TenantImpersonationTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
			scopes_by_consent={consent_name: ["user_impersonate"]},
		)

		def open_support(frappe_mod, _support_mod, _impersonation_mod):
			importlib.import_module("platform_core.api.auth").start_support_session(ticket)
			return frappe_mod.session.sid

		support_sid = tenant_site.run(open_support)
		support_session_id = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE]))

		# 1. A System Manager cannot even grant impersonation consent for their own account.
		sysmgr_sid = tenant_site.open_user_session(SYSTEM_MANAGER_USER)
		with self.assertRaises(PermissionError) as consent_refused:
			tenant_site.call_rpc(
				"platform_core.api.auth.grant_impersonation_consent",
				sid=sysmgr_sid,
				payload={"support_session": support_session_id, "expires_in": 900},
			)
		self.assertEqual(getattr(consent_refused.exception, "http_status_code", None), 403)

		# 2. Direct impersonation call targeting System Manager or Administrator is refused.
		for privileged_target in (SYSTEM_MANAGER_USER, "Administrator"):
			with self.subTest(target=privileged_target):
				with self.assertRaises(PermissionError) as refused:
					tenant_site.call_rpc(
						"frappe.core.doctype.user.user.impersonate",
						sid=support_sid,
						payload={"user": privileged_target, "reason": "Yetkili hesap denemesi"},
					)
				self.assertEqual(getattr(refused.exception, "http_status_code", None), 403)

		# 3. Even if a regular user consented first and was promoted to System Manager before impersonate,
		#    the server still rechecks roles and refuses impersonation.
		promoted_sid = tenant_site.open_user_session(SECOND_MEMBER_USER)
		tenant_site.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=promoted_sid,
			payload={"support_session": support_session_id, "expires_in": 900},
		)
		tenant_site.users[SECOND_MEMBER_USER]["roles"] = ["Employee", "System Manager"]
		with self.assertRaises(PermissionError) as promoted_refused:
			tenant_site.call_rpc(
				"frappe.core.doctype.user.user.impersonate",
				sid=support_sid,
				payload={"user": SECOND_MEMBER_USER, "reason": "Sonradan yetki alan hesap"},
			)
		self.assertEqual(getattr(promoted_refused.exception, "http_status_code", None), 403)
		self.assertEqual(tenant_site.active_sessions[support_sid]["user"], SUPPORT_LOCAL_USER)

	def test_cc_p231_c_revoking_consent_ends_impersonation_session_on_server(self) -> None:
		"""CC-P231-C: revoking consent ends the impersonation session on the server; next request gets 401 or 403."""
		start_clock = datetime(2026, 12, 26, 16, 0, 0)

		# Case 1: target user revokes their impersonation consent on the tenant site.
		site_target_revoke = "cc-p231-c-hedef.example.test"
		press_1, consent_1, ticket_1 = self._open_press_ticket(site_target_revoke, start_clock)
		tenant_1 = _TenantImpersonationTrialSite(
			site_name=site_target_revoke,
			press_harness=press_1,
			initial_epoch=start_clock.timestamp(),
			scopes_by_consent={consent_1: ["user_impersonate"]},
		)
		support_sid_1 = tenant_1.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").start_support_session(ticket_1),
				frappe_mod.session.sid,
			)[1]
		)
		sup_record_1 = next(iter(tenant_1.tables[SUPPORT_SESSION_DOCTYPE]))
		member_sid_1 = tenant_1.open_user_session(TARGET_MEMBER_USER)
		tenant_1.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid_1,
			payload={"support_session": sup_record_1, "expires_in": 1800},
		)
		impersonated_sid_1 = tenant_1.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").impersonate(
					user=TARGET_MEMBER_USER,
					reason="CC-P231-C hedef kullanici riza iptali",
				),
				frappe_mod.session.sid,
			)[1],
			sid=support_sid_1,
			path="/api/method/frappe.core.doctype.user.user.impersonate",
			method="POST",
			form_dict={"user": TARGET_MEMBER_USER, "reason": "CC-P231-C hedef kullanici riza iptali"},
			run_auth_hooks=True,
		)
		# Active before revocation.
		active_user_before = tenant_1.run(
			lambda frappe_mod, _s, _i: frappe_mod.session.user,
			sid=impersonated_sid_1,
			path="/api/method/frappe.auth.get_logged_user",
			method="GET",
			run_auth_hooks=True,
		)
		self.assertEqual(active_user_before, TARGET_MEMBER_USER)

		# Target user withdraws consent.
		revoked_reply = tenant_1.call_rpc(
			"platform_core.api.auth.revoke_impersonation_consent",
			sid=member_sid_1,
			payload={"support_session": sup_record_1},
		)
		self.assertEqual(revoked_reply["status"], "Revoked")
		self.assertNotIn(impersonated_sid_1, tenant_1.active_sessions)

		# Next request on the impersonated session cookie returns 401 or 403.
		with self.assertRaises(Exception) as next_req_1:
			tenant_1.run(
				lambda frappe_mod, _s, _i: frappe_mod.session.user,
				sid=impersonated_sid_1,
				path="/api/method/platform_core.api.auth.get_csrf_token",
				method="GET",
				run_auth_hooks=True,
			)
		self.assertIn(getattr(next_req_1.exception, "http_status_code", None), {401, 403})

		# Even if an in-flight worker still held the session dictionary before cache flush, auth_hooks refuses with 403.
		with self.assertRaises(Exception) as inflight_req_1:
			tenant_1.run(
				lambda frappe_mod, _s, _i: frappe_mod.session.user,
				sid=impersonated_sid_1,
				user=TARGET_MEMBER_USER,
				path="/api/resource/ToDo",
				method="POST",
				run_auth_hooks=True,
			)
		self.assertIn(getattr(inflight_req_1.exception, "http_status_code", None), {401, 403})

		# Case 2: customer owner revokes the Press support consent while impersonation is open.
		site_press_revoke = "cc-p231-c-press.example.test"
		second_press, second_consent, second_ticket = self._open_press_ticket(site_press_revoke, start_clock)
		second_tenant = _TenantImpersonationTrialSite(
			site_name=site_press_revoke,
			press_harness=second_press,
			initial_epoch=start_clock.timestamp(),
			scopes_by_consent={second_consent: ["user_impersonate"]},
		)
		second_support_sid = second_tenant.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").start_support_session(second_ticket),
				frappe_mod.session.sid,
			)[1]
		)
		second_sup_record = next(iter(second_tenant.tables[SUPPORT_SESSION_DOCTYPE]))
		second_member_sid = second_tenant.open_user_session(TARGET_MEMBER_USER)
		second_tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=second_member_sid,
			payload={"support_session": second_sup_record, "expires_in": 1800},
		)
		second_impersonated_sid = second_tenant.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").impersonate(
					user=TARGET_MEMBER_USER,
					reason="CC-P231-C Press destek izni iptali",
				),
				frappe_mod.session.sid,
			)[1],
			sid=second_support_sid,
			path="/api/method/frappe.core.doctype.user.user.impersonate",
			method="POST",
			form_dict={"user": TARGET_MEMBER_USER, "reason": "CC-P231-C Press destek izni iptali"},
			run_auth_hooks=True,
		)

		second_tenant.advance(120)
		second_press.install_and_call(
			CUSTOMER_OWNER,
			"press-cookie-sid-owner-231",
			lambda api_mod, _svc: api_mod.revoke_access(name=second_consent),
		)
		expected_end_time = second_tenant.current_datetime()
		with self.assertRaises(Exception) as second_next_req:
			second_tenant.run(
				lambda frappe_mod, _s, _i: frappe_mod.session.user,
				sid=second_impersonated_sid,
				path="/api/resource/ToDo",
				method="GET",
				run_auth_hooks=True,
			)
		self.assertIn(getattr(second_next_req.exception, "http_status_code", None), {401, 403})
		self.assertNotIn(second_impersonated_sid, second_tenant.active_sessions)
		self.assertEqual(
			second_tenant.tables[SUPPORT_SESSION_DOCTYPE][second_sup_record]["ended_at"],
			expected_end_time,
		)

	def _customer_write(self, tenant, consent_name: str) -> str:
		"""Send a customer write that names the support request. Return the linked session record."""

		def write(frappe_mod, _support_mod, _impersonation_mod) -> str:
			frappe_mod.local.request.headers["X-Support-Session"] = consent_name
			importlib.import_module("platform_core.identity.support_link").check_request()
			return frappe_mod.local.plt_support_link.record_name

		customer_sid = tenant.open_user_session(SECOND_MEMBER_USER)
		return tenant.run(write, sid=customer_sid, path="/api/resource/ToDo", method="POST")

	def _assert_closed_by(self, site_name: str, close) -> None:
		"""Switch for real, close the operator session with ``close`` and expect no link afterwards."""
		tenant, consent_name, record_name, _member, impersonated_sid = self._switched_tenant(site_name)
		self.assertEqual(self._customer_write(tenant, consent_name), record_name)
		close(tenant, impersonated_sid)
		self.assertNotIn(impersonated_sid, tenant.active_sessions)
		self.assertEqual(self._open_keys(tenant), [])
		self._assert_write_refused(tenant, consent_name)

	def _session_policy(self, tenant):
		"""Load the real session policy. Only the company checks that need a bench are replaced."""
		policy = importlib.import_module("platform_core.identity.session_policy")
		policy.time = SimpleNamespace(time=lambda: tenant.epoch)
		policy.verify_current_request = lambda **_kwargs: None
		policy.network_policy = SimpleNamespace(enforce=lambda *_args: None)
		policy.company_status = SimpleNamespace(
			service=lambda: SimpleNamespace(access_open=lambda _site: True)
		)
		policy.site_membership = SimpleNamespace(
			EXEMPT_USERS=frozenset(), membership_ended=lambda *_args: False
		)
		policy.bound_to_site = lambda *_args: True
		policy.effective_idle_seconds = lambda: 3600
		return policy

	def test_a_logout_after_the_switch_ends_the_link(self) -> None:
		def logout(tenant, sid):
			def call(frappe_mod, _support_mod, _impersonation_mod):
				self._session_policy(tenant).on_logout()
				frappe_mod.sessions.delete_session(sid, reason="Logout")

			tenant.run(call, sid=sid, path="/api/method/logout", method="POST", run_auth_hooks=True)

		self._assert_closed_by("cw-p42-d.example.test", logout)

	def test_an_idle_timeout_after_the_switch_ends_the_link(self) -> None:
		def idle(tenant, sid):
			opened = tenant.current_datetime()
			tenant.advance(3601)

			def call(frappe_mod, _support_mod, _impersonation_mod):
				frappe_mod.local.session.data["creation"] = opened
				self._session_policy(tenant).before_request()

			with self.assertRaises(Exception) as ended:
				tenant.run(call, sid=sid, path="/api/resource/ToDo")
			self.assertEqual(type(ended.exception).__name__, "SessionExpiredError")
			self.assertEqual(tenant.deleted_sessions[-1], (sid, "Idle timeout"))

		self._assert_closed_by("cw-p42-e.example.test", idle)

	def test_a_session_without_a_stored_row_is_closed_for_the_link(self) -> None:
		"""An ended membership clears the session rows, and the cache keys stay until they expire."""
		tenant, consent_name, _record, _member, impersonated_sid = self._switched_tenant(
			"cw-p42-f.example.test"
		)
		tenant.active_sessions.pop(impersonated_sid)
		self.assertNotEqual(self._open_keys(tenant), [])
		self._assert_write_refused(tenant, consent_name)

	def test_a_closed_support_session_that_never_switched_ends_the_link(self) -> None:
		tenant, consent_name, record_name, support_sid = self._opened_tenant("cw-p42-g.example.test")
		self.assertEqual(self._customer_write(tenant, consent_name), record_name)
		tenant.active_sessions.pop(support_sid)
		self._assert_write_refused(tenant, consent_name)

	def test_the_link_needs_the_consent_that_opened_the_impersonation(self) -> None:
		tenant, consent_name, _record, _member, _sid = self._switched_tenant("cw-p42-h.example.test")
		consent_key = next(
			key for key in tenant.cache.entries if "plt_support_impersonation:consent:" in key
		)
		tenant.cache.entries[consent_key]["status"] = "Revoked"
		tenant.cache.entries[consent_key]["revoked_at"] = tenant.epoch
		self._assert_write_refused(tenant, consent_name)

	def test_a_customer_document_write_after_the_switch_gets_one_linked_history_row(self) -> None:
		tenant, consent_name, record_name, _member, _sid = self._switched_tenant("cw-p42-i.example.test")

		def write(frappe_mod, _support_mod, _impersonation_mod) -> str:
			frappe_mod.local.request.headers["X-Support-Session"] = consent_name
			importlib.import_module("platform_core.identity.support_link").check_request()
			task = frappe_mod.get_doc({"doctype": "ToDo", "description": "CW-P42 fiktif onay"})
			task.insert()
			return task.name

		customer_sid = tenant.open_user_session(SECOND_MEMBER_USER)
		task_name = tenant.run(write, sid=customer_sid, path="/api/resource/ToDo", method="POST")
		linked = [
			(row, json.loads(row["content"]))
			for row in tenant.tables["Activity Log"].values()
			if "support_linked_write" in str(row.get("content"))
		]
		self.assertEqual(len(linked), 1)
		row, content = linked[0]
		self.assertEqual((row["reference_doctype"], row["reference_name"]), ("ToDo", task_name))
		self.assertEqual((content["support_session"], content["consent"]), (record_name, consent_name))
		self.assertEqual(content["operator_subject"], OPERATOR_SUBJECT)

	def test_revoking_a_support_session_ends_every_consent_the_user_gave_it(self) -> None:
		"""Grant A, impersonate, grant B, then revoke: the session under A must end too."""
		tenant, consent_name, record_name, member_sid, impersonated_sid = self._switched_tenant(
			"cw-p42-j.example.test"
		)
		tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name, "expires_in": 60},
		)
		reply = tenant.call_rpc(
			"platform_core.api.auth.revoke_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name},
		)
		self.assertEqual(len(set(reply["revoked_consents"])), 2)
		self.assertNotIn(impersonated_sid, tenant.active_sessions)
		self._assert_write_refused(tenant, consent_name)

	def test_revoking_finds_a_consent_that_two_grants_at_once_dropped_from_the_list(self) -> None:
		tenant, _consent, record_name, member_sid, _impersonated_sid = self._switched_tenant(
			"cw-p42-k.example.test"
		)

		def index_key(name: str) -> str:
			prefix = getattr(importlib.import_module("platform_core.identity.impersonation"), name)
			return f"{prefix}{tenant.site_name}:{TARGET_MEMBER_USER}"

		def first_entries(frappe_mod, _s, _i) -> list[str]:
			return [member.decode() for member in frappe_mod.cache.smembers(index_key("CONSENT_USER_SET_PREFIX"))]

		def as_the_older_release_stored_it(frappe_mod, _s, _i) -> None:
			"""The older release kept a list, and that list lost the second grant."""
			tenant.cache.sets.pop(tenant.cache.make_key(index_key("CONSENT_USER_SET_PREFIX")))
			frappe_mod.cache.set_value(index_key("CONSENT_USER_PREFIX"), first)

		first = tenant.run(first_entries)
		self.assertEqual(len(first), 1)
		second = tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name, "expires_in": 60},
		)
		tenant.run(as_the_older_release_stored_it)
		reply = tenant.call_rpc(
			"platform_core.api.auth.revoke_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name},
		)
		self.assertEqual(set(reply["revoked_consents"]), {*first, second["consent_id"]})

	def _race(self, tenant, marker: str, other_request) -> list[object]:
		"""Run ``other_request`` once, just before the first write whose key has ``marker``."""
		replies: list[object] = []

		def interleave(raw_key: str) -> None:
			if marker in raw_key and not replies:
				tenant.cache.before_write = None
				replies.append(other_request())

		tenant.cache.before_write = interleave
		return replies

	@staticmethod
	def _service():
		return importlib.import_module("platform_core.identity.impersonation").default_impersonation_service()

	def _switch(self, tenant, support_sid: str, member: str) -> str:
		request = {"user": member, "reason": "Fiktif eszamanli izin incelemesi"}
		return tenant.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").impersonate(**request),
				frappe_mod.session.sid,
			)[1],
			sid=support_sid,
			path="/api/method/frappe.core.doctype.user.user.impersonate",
			method="POST",
			form_dict=request,
			run_auth_hooks=True,
		)

	def test_revoke_all_ends_the_session_of_either_of_two_grants_at_once(self) -> None:
		for index, marker in enumerate((":user", ":pair", ":consent")):
			with self.subTest(second_grant_before=marker):
				tenant, consent_name, record_name, support_sid = self._opened_tenant(f"race-a{index}.example.test")
				member_sid = tenant.open_user_session(TARGET_MEMBER_USER)
				replies: list[dict[str, object]] = []

				def two_grants(_f, _s, _i, record=record_name, trial=tenant, key=marker, out=replies) -> None:
					grant = lambda: self._service().grant_consent(support_session=record, expires_in=600)  # noqa: E731
					second = self._race(trial, key, grant)
					out.append(grant())
					out.extend(second)

				tenant.run(two_grants, sid=member_sid, method="POST")
				self.assertEqual(len(replies), 2)
				impersonated_sid = self._switch(tenant, support_sid, TARGET_MEMBER_USER)
				self.assertIn(impersonated_sid, tenant.active_sessions)
				reply = tenant.call_rpc(
					"platform_core.api.auth.revoke_impersonation_consent", sid=member_sid, payload={}
				)
				self.assertEqual(set(reply["revoked_consents"]), {row["consent_id"] for row in replies})
				self.assertNotIn(impersonated_sid, tenant.active_sessions)
				self._assert_write_refused(tenant, consent_name)

	def test_a_grant_during_a_revoke_stays_usable_and_the_next_revoke_finds_it(self) -> None:
		for index, marker in enumerate((":consent", ":user")):
			with self.subTest(grant_before=marker):
				tenant, _consent, record_name, support_sid = self._opened_tenant(f"race-b{index}.example.test")
				member_sid = tenant.open_user_session(TARGET_MEMBER_USER)
				late: list[dict[str, object]] = []

				def revoke_with_a_late_grant(_f, _s, _i, record=record_name, trial=tenant, key=marker, out=late) -> None:
					grant = lambda: self._service().grant_consent(support_session=record, expires_in=600)  # noqa: E731
					grant()
					second = self._race(trial, key, grant)
					self._service().revoke_consent()
					trial.cache.before_write = None
					# A revoke that never writes the user list leaves nothing to interleave with.
					out.extend(second or [grant()])

				tenant.run(revoke_with_a_late_grant, sid=member_sid, method="POST")
				impersonated_sid = self._switch(tenant, support_sid, TARGET_MEMBER_USER)
				reply = tenant.call_rpc(
					"platform_core.api.auth.revoke_impersonation_consent", sid=member_sid, payload={}
				)
				self.assertIn(late[0]["consent_id"], reply["revoked_consents"])
				self.assertNotIn(impersonated_sid, tenant.active_sessions)

	def test_a_revoke_during_the_switch_leaves_no_open_session(self) -> None:
		tenant, _consent, record_name, support_sid = self._opened_tenant("race-c.example.test")
		member_sid = tenant.open_user_session(TARGET_MEMBER_USER)
		granted = tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name, "expires_in": 600},
		)
		consent_key = tenant.cache.make_key(f"plt_support_impersonation:consent:{granted['consent_id']}")

		def revoked_by_the_customer() -> bool:
			tenant.cache.entries[consent_key].update(status="Revoked", revoked_at=tenant.epoch)
			return True

		self._race(tenant, "plt_support_impersonation:sid:", revoked_by_the_customer)
		before = set(tenant.active_sessions)
		with self.assertRaises(PermissionError):
			self._switch(tenant, support_sid, TARGET_MEMBER_USER)
		self.assertEqual(set(tenant.active_sessions) - before, set())

		closed = [
			row for row in tenant.tables["Activity Log"].values() if "impersonation_closed_at_start" in str(row.content)
		]
		self.assertEqual(len(closed), 1)

	def _revoke(self, tenant, member_sid: str) -> dict[str, object]:
		return tenant.call_rpc("platform_core.api.auth.revoke_impersonation_consent", sid=member_sid, payload={})

	def test_a_revoke_that_was_not_stored_is_not_reported_as_done(self) -> None:
		tenant, _consent, _record, member_sid, impersonated_sid = self._switched_tenant("race-e.example.test")
		tenant.cache.lost_write = ":consent:"
		with self.assertRaises(PermissionError):
			self._revoke(tenant, member_sid)
		self.assertNotIn(impersonated_sid, tenant.active_sessions)
		tenant.cache.lost_write = None
		self.assertEqual(len(self._revoke(tenant, member_sid)["revoked_consents"]), 1)

	def test_a_second_revoke_ends_the_session_that_the_first_one_left_open(self) -> None:
		tenant, _consent, _record, member_sid, impersonated_sid = self._switched_tenant("race-f.example.test")
		tenant.cache.failed_read = importlib.import_module(
			"platform_core.identity.impersonation"
		).CONSENT_SIDS_SET_PREFIX
		with self.assertRaises(ConnectionError):
			self._revoke(tenant, member_sid)
		tenant.cache.failed_read = None
		self.assertIn(impersonated_sid, tenant.active_sessions)
		self.assertEqual(self._revoke(tenant, member_sid)["ended_sessions"], 1)
		self.assertNotIn(impersonated_sid, tenant.active_sessions)
		self.assertEqual(self._revoke(tenant, member_sid)["ended_sessions"], 0)

	def _failed_revoke(self, tenant, member_sid: str, error: type[Exception]) -> None:
		"""Revoke with a failing request. Frappe then rolls the database back."""
		with self.assertRaises(error):
			self._revoke(tenant, member_sid)
		tenant.rollback_activity()

	def _recorded_revokes(self, tenant) -> list[str]:
		payloads = [
			json.loads(row.content)
			for row in tenant.tables["Activity Log"].values()
			if "impersonation_consent_revoked" in str(row.content)
		]
		return sorted(payload["consent_id"] for payload in payloads)

	def test_every_revoke_is_recorded_once_even_if_the_first_request_failed(self) -> None:
		tenant, _consent, record_name, member_sid, _impersonated_sid = self._switched_tenant("race-g.example.test")
		second = tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name, "expires_in": 600},
		)
		tenant.commit_activity()
		tenant.cache.lost_write = f":consent:{second['consent_id']}"
		self._failed_revoke(tenant, member_sid, PermissionError)
		self.assertEqual(len(self._recorded_revokes(tenant)), 1)
		tenant.cache.lost_write = None
		revoked = self._revoke(tenant, member_sid)["revoked_consents"]
		self.assertEqual(len(revoked), 2)
		self._revoke(tenant, member_sid)
		self.assertEqual(self._recorded_revokes(tenant), sorted(revoked))

	def test_a_revoke_is_recorded_after_its_sessions_could_not_be_listed(self) -> None:
		tenant, _consent, _record, member_sid, _impersonated_sid = self._switched_tenant("race-h.example.test")
		tenant.commit_activity()
		tenant.cache.failed_read = ":sids_set:"
		self._failed_revoke(tenant, member_sid, ConnectionError)
		self.assertEqual(self._recorded_revokes(tenant), [])
		tenant.cache.failed_read = None
		self.assertEqual(self._recorded_revokes(tenant), [])
		revoked = self._revoke(tenant, member_sid)["revoked_consents"]
		self.assertEqual(self._recorded_revokes(tenant), revoked)

	def test_revoke_all_does_not_skip_a_consent_it_could_not_read(self) -> None:
		tenant, _consent, record_name, member_sid, _impersonated_sid = self._switched_tenant("race-i.example.test")
		second = tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name, "expires_in": 600},
		)
		tenant.cache.unreadable_value = f":consent:{second['consent_id']}"
		with self.assertRaises(ConnectionError):
			self._revoke(tenant, member_sid)
		tenant.cache.unreadable_value = None
		self.assertIn(second["consent_id"], self._revoke(tenant, member_sid)["revoked_consents"])

	def test_the_index_of_a_consent_lives_as_long_as_the_longest_consent(self) -> None:
		module = importlib.import_module("platform_core.identity.impersonation")
		self.assertGreaterEqual(module.REVOKED_TOMBSTONE_SECONDS, module.MAX_CONSENT_SECONDS)

	def test_revoke_all_does_not_touch_the_consent_of_another_customer(self) -> None:
		tenant, _consent, record_name, support_sid = self._opened_tenant("race-d.example.test")
		member_sids = {
			member: tenant.open_user_session(member) for member in (TARGET_MEMBER_USER, SECOND_MEMBER_USER)
		}
		for member_sid in member_sids.values():
			tenant.call_rpc(
				"platform_core.api.auth.grant_impersonation_consent",
				sid=member_sid,
				payload={"support_session": record_name, "expires_in": 600},
			)
		tenant.call_rpc(
			"platform_core.api.auth.revoke_impersonation_consent",
			sid=member_sids[TARGET_MEMBER_USER],
			payload={},
		)
		with self.assertRaises(PermissionError):
			self._switch(tenant, support_sid, TARGET_MEMBER_USER)
		self.assertIn(self._switch(tenant, support_sid, SECOND_MEMBER_USER), tenant.active_sessions)

	def _opened_tenant(self, site_name: str):
		start_clock = datetime(2026, 12, 26, 17, 0, 0)
		press_site, consent_name, ticket = self._open_press_ticket(site_name, start_clock)
		tenant = _TenantImpersonationTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
			scopes_by_consent={consent_name: ["user_impersonate"]},
		)
		support_sid = tenant.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").start_support_session(ticket),
				frappe_mod.session.sid,
			)[1]
		)
		return tenant, consent_name, next(iter(tenant.tables[SUPPORT_SESSION_DOCTYPE])), support_sid

	def _switched_tenant(self, site_name: str, *, consent_seconds: int = 1800):
		"""Open a support session and switch it to a consented impersonation, both for real."""
		tenant, consent_name, record_name, support_sid = self._opened_tenant(site_name)
		self.assertEqual(self._customer_write(tenant, consent_name), record_name)
		member_sid = tenant.open_user_session(TARGET_MEMBER_USER)
		tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name, "expires_in": consent_seconds},
		)
		request = {"user": TARGET_MEMBER_USER, "reason": "CW-P42 fiktif kayit incelemesi"}
		impersonated_sid = tenant.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").impersonate(**request),
				frappe_mod.session.sid,
			)[1],
			sid=support_sid,
			path="/api/method/frappe.core.doctype.user.user.impersonate",
			method="POST",
			form_dict=request,
			run_auth_hooks=True,
		)
		self.assertNotEqual(impersonated_sid, support_sid)
		return tenant, consent_name, record_name, member_sid, impersonated_sid

	def _assert_write_refused(self, tenant, consent_name: str) -> None:
		with self.assertRaises(PermissionError):
			self._customer_write(tenant, consent_name)

	def _open_keys(self, tenant) -> list[str]:
		return [key for key in tenant.cache.entries if "plt_support_open:record:" in key]

	def test_a_customer_write_stays_linked_after_the_switch_until_the_consent_is_revoked(self) -> None:
		"""CW-P42: the switch to impersonation keeps the support session open for the customer."""
		tenant, consent_name, record_name, member_sid, _sid = self._switched_tenant("cw-p42-a.example.test")
		self.assertEqual(self._customer_write(tenant, consent_name), record_name)

		tenant.call_rpc(
			"platform_core.api.auth.revoke_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name},
		)
		self.assertEqual(self._open_keys(tenant), [])
		self._assert_write_refused(tenant, consent_name)

	def test_a_customer_write_is_refused_after_the_impersonation_expired(self) -> None:
		tenant, consent_name, _record, _member, impersonated_sid = self._switched_tenant(
			"cw-p42-b.example.test", consent_seconds=600
		)
		tenant.advance(601)
		# No request has closed the session yet, so the key is still in the cache.
		self._assert_write_refused(tenant, consent_name)
		with self.assertRaises(PermissionError):
			tenant.run(
				lambda frappe_mod, _s, _i: frappe_mod.session.user,
				sid=impersonated_sid,
				path="/api/resource/ToDo",
				run_auth_hooks=True,
			)
		self.assertEqual(self._open_keys(tenant), [])

	def test_the_switch_takes_over_only_the_key_of_its_own_support_session(self) -> None:
		"""A newer support session of another record keeps its own key, and ending one leaves the other."""
		tenant, _consent, record_name, _member, impersonated_sid = self._switched_tenant(
			"cw-p42-c.example.test"
		)
		open_key = tenant.cache.make_key("plt_support_open:record:" + record_name)
		self.assertEqual(tenant.cache.entries[open_key], impersonated_sid)
		tenant.cache.set_value("plt_support_open:record:" + record_name, "newer-sid")
		tenant.run(
			lambda _f, _s, impersonation_mod: (
				impersonation_mod.FrappeImpersonationSessionGateway().terminate_impersonated_session(
					impersonated_sid, reason="Closed"
				)
			)
		)
		self.assertEqual(tenant.cache.entries[open_key], "newer-sid")

	def test_impersonation_requires_active_support_session_and_impersonation_scope(self) -> None:
		"""Without an active support session AND the `user_impersonate` scope, impersonation is denied."""
		start_clock = datetime(2026, 12, 26, 17, 0, 0)
		site_name = "cc-p231-kapsam.example.test"
		press_site, consent_name, ticket = self._open_press_ticket(site_name, start_clock)
		# Read-only record scope WITHOUT user_impersonate.
		tenant_site = _TenantImpersonationTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
			scopes_by_consent={consent_name: []},
			records_by_consent={consent_name: {"doctype": "ToDo", "name": "CC-P231-OKUMA-1"}},
		)

		# 1. Administrator, System Manager or regular user without an active support session cannot impersonate.
		for non_support_actor in ("Administrator", SYSTEM_MANAGER_USER, TARGET_MEMBER_USER):
			actor_sid = tenant_site.open_user_session(non_support_actor)
			with self.subTest(actor=non_support_actor):
				with self.assertRaises(PermissionError) as refused:
					tenant_site.call_rpc(
						"frappe.core.doctype.user.user.impersonate",
						sid=actor_sid,
						payload={"user": SECOND_MEMBER_USER, "reason": "Oturumsuz temsil denemesi"},
					)
				self.assertEqual(getattr(refused.exception, "http_status_code", None), 403)

		# 2. Active support session with only read-only record scope (no user_impersonate scope) is refused.
		readonly_support_sid = tenant_site.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").start_support_session(ticket),
				frappe_mod.session.sid,
			)[1]
		)
		readonly_sup_id = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE]))
		member_sid = tenant_site.open_user_session(TARGET_MEMBER_USER)
		with self.assertRaises(PermissionError) as grant_without_scope:
			tenant_site.call_rpc(
				"platform_core.api.auth.grant_impersonation_consent",
				sid=member_sid,
				payload={"support_session": readonly_sup_id, "expires_in": 900},
			)
		self.assertEqual(getattr(grant_without_scope.exception, "http_status_code", None), 403)

		with self.assertRaises(PermissionError) as impersonate_without_scope:
			tenant_site.call_rpc(
				"frappe.core.doctype.user.user.impersonate",
				sid=readonly_support_sid,
				payload={"user": TARGET_MEMBER_USER, "reason": "Kapsamsiz temsil denemesi"},
			)
		self.assertEqual(getattr(impersonate_without_scope.exception, "http_status_code", None), 403)

	def test_impersonation_service_accepts_constructor_injected_collaborators(self) -> None:
		"""`SupportImpersonationService` runs purely through constructor-injected collaborators."""
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		from platform_core.identity import impersonation

		now = [2_000_000.0]
		audit_events: list[dict[str, object]] = []
		ended_sessions: list[tuple[str, str]] = []

		consent_store = impersonation.InMemoryImpersonationConsentStore()

		class FakeGateway:
			def __init__(self) -> None:
				self.actor = TARGET_MEMBER_USER
				self.sid = "member-sid"
				self.impersonated_by: str | None = None
				self.support_records = {
					"plt-sup-1": impersonation.SupportSessionSnapshot(
						record_name="plt-sup-1",
						site="cc-p231-unit.example.test",
						press_consent="SA-UNIT-1",
						consent_version=1,
						operator_issuer=OPERATOR_ISSUER,
						operator_subject=OPERATOR_SUBJECT,
						keycloak_session_id=KEYCLOAK_SESSION_ID,
						scopes=("user_impersonate",),
						expires_at=now[0] + 3600,
						ended=False,
					)
				}
				self.active_bindings = {
					"sup-sid": impersonation.ActiveSupportBinding(
						sid="sup-sid",
						site="cc-p231-unit.example.test",
						support_user=SUPPORT_LOCAL_USER,
						record_name="plt-sup-1",
						press_consent="SA-UNIT-1",
						consent_version=1,
						session_key="k" * 43,
						operator_issuer=OPERATOR_ISSUER,
						operator_subject=OPERATOR_SUBJECT,
						keycloak_session_id=KEYCLOAK_SESSION_ID,
						scopes=("user_impersonate",),
						ends_at=now[0] + 3600,
					)
				}
				self.impersonation_bindings: dict[str, impersonation.ActiveImpersonationBinding] = {}
				self.roles = {
					SUPPORT_LOCAL_USER: (SUPPORT_SESSION_ROLE,),
					TARGET_MEMBER_USER: ("Employee",),
					SYSTEM_MANAGER_USER: ("System Manager",),
				}

			def current_site(self) -> str:
				return "cc-p231-unit.example.test"

			def current_user(self) -> str:
				return self.actor

			def current_sid(self) -> str:
				return self.sid

			def current_impersonator(self) -> str | None:
				return self.impersonated_by

			def has_authorization_header(self) -> bool:
				return False

			def is_forbidden_impersonated_request(self) -> bool:
				return False

			def configured_support_user(self) -> str:
				return SUPPORT_LOCAL_USER

			def user_enabled(self, user: str) -> bool:
				return user in self.roles

			def roles_of(self, user: str) -> tuple[str, ...]:
				return self.roles.get(user, ())

			def has_impersonate_permission(self, user: str) -> bool:
				return SUPPORT_SESSION_ROLE in self.roles.get(user, ())

			def member_allowed_on_site(self, user: str) -> bool:
				return user in {TARGET_MEMBER_USER, SYSTEM_MANAGER_USER}

			def get_support_session(self, record_name: str):
				return self.support_records.get(record_name)

			def get_active_support_binding(self, sid: str):
				return self.active_bindings.get(sid)

			def save_impersonation_binding(self, binding: impersonation.ActiveImpersonationBinding) -> None:
				self.impersonation_bindings[binding.sid] = binding

			def get_impersonation_binding(self, sid: str):
				return self.impersonation_bindings.get(sid)

			def persist_records(self) -> None:
				pass

			def list_impersonation_sids_for_consent(self, consent_id: str) -> tuple[str, ...]:
				return tuple(
					b.sid for b in self.impersonation_bindings.values() if b.user_consent_id == consent_id
				)

			def switch_to_impersonated_session(
				self,
				*,
				previous_sid: str,
				target_user: str,
				support_user: str,
				support_session: str,
				operator_issuer: str,
				operator_subject: str,
				keycloak_session_id: str,
				reason: str,
			) -> str:
				self.active_bindings.pop(previous_sid, None)
				self.actor = target_user
				self.sid = "imp-sid-1"
				self.impersonated_by = support_user
				return self.sid

			def terminate_impersonated_session(
				self,
				sid: str,
				*,
				reason: str,
				stamp_support_session_end: str | None = None,
				ended_at: float | None = None,
			) -> None:
				self.impersonation_bindings.pop(sid, None)
				ended_sessions.append((sid, reason))

			def deny(self, message: str) -> None:
				raise PermissionError(message)

		gateway = FakeGateway()
		service = impersonation.SupportImpersonationService(
			consent_store=consent_store,
			session_gateway=gateway,
			press_verifier=lambda session_key, site_name: {"consent": "SA-UNIT-1", "expires_in": 1800},
			audit_recorder=lambda payload: audit_events.append(payload),
			clock=lambda: now[0],
		)

		granted = service.grant_consent(support_session="plt-sup-1", expires_in=600)
		self.assertEqual(granted["status"], "Active")

		gateway.actor = SUPPORT_LOCAL_USER
		gateway.sid = "sup-sid"
		with self.assertRaises(PermissionError):
			service.impersonate(user=SYSTEM_MANAGER_USER, reason="Sistem yoneticisi testi")

		opened = service.impersonate(user=TARGET_MEMBER_USER, reason=" Riza ile inceleme ")
		self.assertEqual(opened["user"], TARGET_MEMBER_USER)
		self.assertEqual(gateway.sid, "imp-sid-1")

		service.record_write(SimpleNamespace(doctype="ToDo", name="TODO-UNIT-1"), action="insert")
		write_events = [ev for ev in audit_events if ev.get("event") == "impersonated_write"]
		self.assertEqual(len(write_events), 1)
		self.assertEqual(write_events[0]["support_session"], "plt-sup-1")
		self.assertEqual(write_events[0]["operator_subject"], OPERATOR_SUBJECT)

		gateway.actor = TARGET_MEMBER_USER
		gateway.sid = "member-sid"
		gateway.impersonated_by = None
		service.revoke_consent(support_session="plt-sup-1")
		self.assertEqual(ended_sessions, [("imp-sid-1", "Impersonation consent revoked")])

	def test_turkish_translations_exist_for_all_impersonation_messages(self) -> None:
		"""Every user-visible impersonation string and role label has a Turkish row in `tr.csv`."""
		import csv
		import re

		catalog_path = PACKAGE / "translations" / "tr.csv"
		with catalog_path.open(encoding="utf-8", newline="") as handle:
			rows = {(row[0], row[2]) for row in csv.reader(handle) if len(row) == 3 and row[1]}

		self.assertIn((SUPPORT_SESSION_ROLE, ""), rows)
		impersonation_src = "".join(p.read_text("utf-8") for p in PACKAGE.glob("identity/impersonation*.py"))
		deny_messages = set(re.findall(r'\.deny\(\s*"([^"]+)"\s*\)', impersonation_src))
		direct_messages = set(
			re.findall(
				r'_\(\s*"([^"]+)",\s*context=(?:TRANSLATION_CONTEXT|"platform_core\.identity")\s*\)',
				impersonation_src,
			)
		)
		expected_pairs = {(msg, "platform_core.identity") for msg in (deny_messages | direct_messages)}
		self.assertTrue(expected_pairs)
		self.assertEqual(expected_pairs - rows, set())


if __name__ == "__main__":
	unittest.main()
