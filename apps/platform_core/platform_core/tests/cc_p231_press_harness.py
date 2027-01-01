# SPDX-License-Identifier: MIT
"""CC-P231 shared fixtures: fictional constants, trial cache and the Press consent harness."""

from __future__ import annotations

import copy
import importlib
import io
import json
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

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
