# SPDX-License-Identifier: MIT
"""CC-P229: durable immutable tenant support session record bound to operator identity and consent.

Expected behaviour from task CC-P229 (SA-27):

- Press stamps the support operator's verified Keycloak `iss` and `sub` onto the `Support Access`
  consent record and binds the operator's active Keycloak session ID to the single-use ticket.
- Opening a consented tenant support session writes a durable `PLT Support Session` record on the
  tenant site carrying the consent version, operator `iss` and `sub`, Keycloak session ID, record
  scope, start time and end time.
- `PLT Support Session` is registered in the immutable append-only audit types list
  (`CORE_AUDIT_DOCTYPES` and `ai_write_closed_doctypes`).
- CC-P229-A: an operator opens a consented support session on an isolated `cc-p229` trial site;
  the persisted `PLT Support Session` record shows the operator (`iss`, `sub`, Keycloak session ID)
  and the approved record scope.
- CC-P229-B: the customer revokes consent (and, in a separate trial site, consent expires); the
  `PLT Support Session` record records the end timestamp (`ended_at`).
- CC-P229-C: an administrator attempts to modify, rename, delete or forge the `PLT Support Session`
  record; every modification attempt is rejected on the server and the stored record is unchanged.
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
PRESS_PACKAGE = REPO_ROOT / "apps" / "press_tr" / "press_tr"
SUPPORT_SESSION_DOCTYPE = "PLT Support Session"
SUPPORT_SESSION_JSON = (
	PACKAGE / "identity" / "doctype" / "plt_support_session" / "plt_support_session.json"
)
PRESS_SUPPORT_CUSTOM_JSON = PRESS_PACKAGE / "press_identity" / "custom" / "support_access.json"

OPERATOR_USER = "destek.operator@cc-p229.example.test"
OPERATOR_ISSUER = "https://kimlik.cc-p229.example.test/realms/platform"
OPERATOR_SUBJECT = "00000000-0000-4000-8000-000000229a01"
KEYCLOAK_SESSION_ID = "00000000-0000-4000-8000-00000022951d"
CUSTOMER_OWNER = "musteri.sahip@cc-p229.example.test"
TENANT_ADMIN_USER = "yonetici@cc-p229.example.test"
SUPPORT_LOCAL_USER = "support-session@cc-p229.example.test"
APPROVED_SCOPE_RECORD = {"doctype": "ToDo", "name": "CC-P229-GOREV-1"}


def _build_module(module_name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


class _AttrDict(dict):
	def __getattr__(self, key: str):
		return self.get(key)

	def __setattr__(self, key: str, assigned) -> None:
		self[key] = assigned


class _HttpReply(io.BytesIO):
	def __init__(self, body: dict, status: int = 200) -> None:
		super().__init__(json.dumps(body).encode("utf-8"))
		self.status = status

	def __enter__(self):
		return self

	def __exit__(self, *_unused) -> None:
		self.close()


class _TrialCache:
	"""Isolated site-scoped cache double supporting both Press and tenant operations."""

	def __init__(self, site_name: str) -> None:
		self._site_name = site_name
		self.entries: dict[str, object] = {}
		self.lifetimes: dict[str, int | None] = {}

	def make_key(self, raw_key: str) -> str:
		return f"{self._site_name}|{raw_key}"

	def set_value(self, raw_key: str, stored_value: object, expires_in_sec: int | None = None) -> None:
		scoped = self.make_key(raw_key)
		self.entries[scoped] = copy.deepcopy(stored_value)
		self.lifetimes[scoped] = expires_in_sec

	def get_value(self, raw_key: str, **_unused):
		scoped = self.make_key(raw_key)
		if scoped not in self.entries:
			return None
		return copy.deepcopy(self.entries[scoped])

	def delete_value(self, raw_key: str) -> None:
		scoped = self.make_key(raw_key)
		self.entries.pop(scoped, None)
		self.lifetimes.pop(scoped, None)

	def delete(self, *scoped_keys: str) -> int:
		removed = 0
		for scoped in scoped_keys:
			if self.entries.pop(scoped, None) is not None:
				self.lifetimes.pop(scoped, None)
				removed += 1
		return removed


class _PressConsentHarnesses:
	"""In-memory Press trial harness running the real `press_tr.support.service` and `api.support`."""

	def __init__(self, *, site_name: str, initial_clock: datetime) -> None:
		self.site_name = site_name
		self.now = initial_clock
		self.cache = _TrialCache("press.cc-p229.example.test")
		self.consents: dict[str, _AttrDict] = {}
		self.comments: list[dict[str, object]] = []
		self.sites: dict[str, _AttrDict] = {
			site_name: _AttrDict(name=site_name, team="cc-p229-musteri-takim", status="Active")
		}
		self.teams: dict[str, str] = {"cc-p229-musteri-takim": CUSTOMER_OWNER}
		self.identity_links: dict[str, _AttrDict] = {
			OPERATOR_USER: _AttrDict(
				name="ptr-link-cc-p229-op",
				user=OPERATOR_USER,
				issuer=OPERATOR_ISSUER,
				subject=OPERATOR_SUBJECT,
			)
		}
		self.keycloak_sessions: dict[str, _AttrDict] = {
			"ptr-kc-map-1": _AttrDict(
				name="ptr-kc-map-1",
				identity_link="ptr-link-cc-p229-op",
				keycloak_sid=KEYCLOAK_SESSION_ID,
				press_sid="press-cookie-sid-op-1",
			)
		}
		self.roles_by_user: dict[str, list[str]] = {
			OPERATOR_USER: ["Press Support Agent"],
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
				self.name = getattr(self, "name", None) or f"SA-CC-P229-{harness._counter:04d}"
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
		frappe_rate = _build_module(
			"frappe.rate_limiter",
			rate_limit=lambda **_unused: (lambda fn: fn),
		)
		frappe_sessions = _build_module("frappe.sessions", delete_session=lambda *_a, **_k: None)
		frappe_handler = _build_module("frappe.handler", logout=object())
		press_utils = _build_module("press.utils", get_current_team=lambda: "cc-p229-destek-takim")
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


class _TenantTrialSite:
	"""Isolated tenant Frappe site running real `platform_core` auth, hooks and audit guards."""

	def __init__(self, *, site_name: str, press_harness: _PressConsentHarnesses, initial_epoch: float) -> None:
		self.site_name = site_name
		self.press_harness = press_harness
		self.epoch = initial_epoch
		self.cache = _TrialCache(site_name)
		self.tables: dict[str, dict[str, _AttrDict]] = {SUPPORT_SESSION_DOCTYPE: {}}
		self.deleted_sessions: list[tuple[str, str | None]] = []
		self.users: dict[str, dict[str, object]] = {
			SUPPORT_LOCAL_USER: {"enabled": 1, "roles": ["PLT Support Session"]},
			TENANT_ADMIN_USER: {"enabled": 1, "roles": ["System Manager", "Tenant Admin"]},
			"Administrator": {"enabled": 1, "roles": ["Administrator", "System Manager"]},
		}
		self._id_seq = 0

	def current_datetime(self) -> datetime:
		return datetime.fromtimestamp(self.epoch)

	def advance(self, seconds: int) -> None:
		self.epoch += seconds
		self.press_harness.advance(seconds)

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

	def run(self, callback, *, user: str = "Guest", sid: str = "Guest", path: str = "/app", method: str = "GET"):
		site = self

		class TenantPermissionError(PermissionError):
			http_status_code = 403

		class TenantAuthenticationError(Exception):
			http_status_code = 401

		class SessionExpiredError(Exception):
			http_status_code = 401

		class TenantValidationError(ValueError):
			http_status_code = 400

		class TimestampMismatchError(TenantValidationError):
			pass

		class DuplicateEntryError(Exception):
			pass

		class DoesNotExistError(LookupError):
			pass

		def throw_error(message: str, exc=TenantPermissionError, **_unused):
			if isinstance(exc, type) and issubclass(exc, BaseException):
				raise exc(message)
			raise TenantPermissionError(message)

		class DocumentBase:
			def __init__(self, initial: dict[str, object] | None = None) -> None:
				self.flags = SimpleNamespace(retention_purge=False, ignore_permissions=False)
				self._unsaved = True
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

			def as_dict(self) -> dict[str, object]:
				return {
					field_key: copy.deepcopy(field_val)
					for field_key, field_val in vars(self).items()
					if not field_key.startswith("_") and field_key != "flags"
				}

			def has_permission(self, permtype: str = "read", *, debug: bool = False, user: str | None = None) -> bool:
				return permtype == "read"

			def check_permission(self, permtype: str = "read") -> None:
				active_user = frappe_mod.session.user
				if active_user == "Administrator":
					return
				if not self.has_permission(permtype, user=active_user):
					throw_error("Not permitted", TenantPermissionError)

			def db_insert(self, **_unused) -> None:
				if not getattr(self, "name", None):
					site._id_seq += 1
					self.name = f"plt-sup-{site._id_seq:04d}"
				bucket = site.tables.setdefault(self.doctype, {})
				if self.name in bucket:
					raise DuplicateEntryError(self.name)
				now_str = site.current_datetime().isoformat(sep=" ")
				self.creation = getattr(self, "creation", None) or now_str
				self.modified = getattr(self, "modified", None) or now_str
				self._unsaved = False
				bucket[self.name] = _AttrDict(copy.deepcopy(self.as_dict()))

			def insert(self, ignore_permissions: bool = False) -> DocumentBase:
				if not ignore_permissions:
					self.check_permission("create")
				before_insert_fn = getattr(self, "before_insert", None)
				if callable(before_insert_fn):
					before_insert_fn()
				subscription_mod = importlib.import_module("platform_core.subscription")
				subscription_mod.guard_document(self, "before_validate")
				validate_fn = getattr(self, "validate", None)
				if callable(validate_fn):
					validate_fn()
				self.db_insert()
				return self

			def save(self, ignore_permissions: bool = False) -> DocumentBase:
				if not ignore_permissions:
					self.check_permission("write")
				subscription_mod = importlib.import_module("platform_core.subscription")
				subscription_mod.guard_document(self, "before_validate")
				validate_fn = getattr(self, "validate", None)
				if callable(validate_fn):
					validate_fn()
				bucket = site.tables.setdefault(self.doctype, {})
				self.modified = site.current_datetime().isoformat(sep=" ")
				self._unsaved = False
				bucket[self.name] = _AttrDict(copy.deepcopy(self.as_dict()))
				return self

			def delete(self, ignore_permissions: bool = False) -> None:
				if not ignore_permissions:
					self.check_permission("delete")
				on_trash_fn = getattr(self, "on_trash", None)
				if callable(on_trash_fn):
					on_trash_fn()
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

		def db_exists(doctype_name: str, record_id=None) -> bool:
			bucket = site.tables.get(doctype_name, {})
			if isinstance(record_id, str):
				return record_id in bucket
			return False

		def db_get_value(doctype_name: str, target, fieldname=None, as_dict: bool = False, **_unused):
			if doctype_name == "User":
				account = site.users.get(str(target))
				if account is None:
					return None
				return account.get(str(fieldname))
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

		def db_get_all(doctype_name: str, filters=None, fields=None, pluck: str | None = None, **_unused):
			rows = list(site.tables.get(doctype_name, {}).values())
			matched = []
			for row in rows:
				if isinstance(filters, dict) and any(row.get(k) != v for k, v in filters.items()):
					continue
				if pluck:
					matched.append(copy.deepcopy(row.get(pluck)))
				elif fields:
					matched.append(_AttrDict({col: copy.deepcopy(row.get(col)) for col in fields}))
				else:
					matched.append(_AttrDict(copy.deepcopy(row)))
			return matched

		def login_as(login_user: str) -> None:
			frappe_mod.local.session.user = login_user
			frappe_mod.local.session.sid = "tenant-cookie-sid-1"

		def delete_session(target_sid: str, user: str | None = None, reason: str | None = None) -> None:
			site.deleted_sessions.append((target_sid, reason))

		def get_meta(doctype_name: str):
			if doctype_name == SUPPORT_SESSION_DOCTYPE and SUPPORT_SESSION_JSON.is_file():
				definition = json.loads(SUPPORT_SESSION_JSON.read_text(encoding="utf-8"))
				fields = [SimpleNamespace(**entry) for entry in definition.get("fields", ())]
				return SimpleNamespace(name=doctype_name, istable=0, issingle=0, is_virtual=0, fields=fields)
			return SimpleNamespace(name=doctype_name, istable=0, issingle=0, is_virtual=0, fields=[])

		local_ns = SimpleNamespace(
			site=self.site_name,
			session=_AttrDict(user=user, sid=sid, data=_AttrDict()),
			request=SimpleNamespace(path=path, method=method),
			login_manager=SimpleNamespace(login_as=login_as),
			flags=_AttrDict(in_install=False, in_migrate=False, in_patch=False, mute_messages=False),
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

		from contextlib import contextmanager

		@contextmanager
		def fake_savepoint(catch=()):
			try:
				yield
			except catch:
				return

		frappe_utils = _build_module(
			"frappe.utils",
			now_datetime=self.current_datetime,
			get_datetime=lambda moment: (
				moment if isinstance(moment, datetime) else datetime.fromisoformat(str(moment))
			),
			cint=lambda number: int(number or 0),
			cstr=lambda text: "" if text is None else str(text),
			time_diff_in_seconds=lambda later, earlier: (later - earlier).total_seconds(),
			get_system_timezone=lambda: "Europe/Istanbul",
			add_to_date=lambda moment, **parts: moment + timedelta(**parts),
			get_url=lambda: f"https://{self.site_name}",
			validate_email_address=lambda addr, *_a, **_k: addr,
		)
		frappe_sessions = _build_module(
			"frappe.sessions",
			delete_session=delete_session,
			clear_sessions=lambda *_a, **_k: None,
			get_sessions_to_clear=lambda *_a, **_k: [],
		)
		frappe_model = _build_module(
			"frappe.model",
			NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break", "HTML", "Button"),
			get_permitted_fields=lambda *_a, **_k: [],
		)
		frappe_model.__path__ = []
		frappe_utils.__path__ = []
		frappe_document = _build_module("frappe.model.document", Document=DocumentBase)
		frappe_rename = _build_module("frappe.model.rename_doc", rename_doc=lambda *_a, **_k: None)
		frappe_password = _build_module(
			"frappe.utils.password",
			delete_all_passwords_for=lambda *_a, **_k: None,
			encrypt=lambda raw: raw,
			decrypt=lambda raw: raw,
		)
		frappe_rate = _build_module(
			"frappe.rate_limiter",
			rate_limit=lambda **_unused: (lambda fn: fn),
		)
		frappe_auth = _build_module("frappe.auth", clear_cookies=lambda: None)
		frappe_permissions = _build_module("frappe.permissions", is_system_user=lambda *_a, **_k: True)
		frappe_database = _build_module("frappe.database")
		frappe_database.__path__ = []
		frappe_database_mod = _build_module("frappe.database.database", savepoint=fake_savepoint)

		consent_names = list(self.press_harness.consents) or ["SA-CC-P229-0001"]
		record_map = {consent_id: dict(APPROVED_SCOPE_RECORD) for consent_id in consent_names}

		frappe_mod = FrappeStandIn("frappe")
		frappe_mod.__path__ = []
		frappe_mod.__dict__.update(
			local=local_ns,
			conf=_AttrDict(
				support_press_url="https://press.cc-p229.internal.test",
				support_session_user=SUPPORT_LOCAL_USER,
				support_session_records=record_map,
				keycloak_organization_id="00000000-0000-4000-8000-000000229000",
			),
			form_dict=_AttrDict(),
			_dict=_AttrDict,
			cache=self.cache,
			whitelist=lambda *_a, **_k: (lambda fn: fn),
			_=lambda text, context=None: text,
			throw=throw_error,
			logger=lambda *_a, **_k: SimpleNamespace(info=lambda *_la, **_lk: None, warning=lambda *_la, **_lk: None),
			get_roles=lambda target_user=None: list(
				site.users.get(target_user or frappe_mod.session.user, {}).get("roles", ())
			),
			get_request_header=lambda *_a, **_k: None,
			get_installed_apps=lambda **_k: ["frappe", "platform_core"],
			get_hooks=lambda *_a, **_k: [],
			get_doc=get_doc,
			get_all=db_get_all,
			get_meta=get_meta,
			has_permission=lambda doctype_name, ptype="read", doc=None, user=None, **_k: ptype == "read",
			db=SimpleNamespace(
				exists=db_exists,
				get_value=db_get_value,
				set_value=db_set_value,
				get_all=db_get_all,
				count=lambda dt: len(site.tables.get(dt, {})),
				commit=lambda: None,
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
		api_pkg = _build_module("platform_core.api")
		api_pkg.__path__ = [str(PACKAGE / "api")]
		stand_ins = {
			"frappe": frappe_mod,
			"frappe.auth": frappe_auth,
			"frappe.permissions": frappe_permissions,
			"frappe.utils": frappe_utils,
			"frappe.utils.password": frappe_password,
			"frappe.sessions": frappe_sessions,
			"frappe.model": frappe_model,
			"frappe.model.document": frappe_document,
			"frappe.model.rename_doc": frappe_rename,
			"frappe.database": frappe_database,
			"frappe.database.database": frappe_database_mod,
			"frappe.rate_limiter": frappe_rate,
			"frappe.translate": _build_module("frappe.translate", get_all_languages=lambda: ["tr", "en"]),
			"platform_core.api": api_pkg,
			"platform_core.shell.api": _build_module(
				"platform_core.shell.api", forget_user_bootstrap=lambda *_a, **_k: None
			),
			"platform_core.shell.http": _build_module(
				"platform_core.shell.http",
				no_store=lambda fn: fn,
				require_session=lambda: frappe_mod.session.user,
			),
			"platform_core.shell.collection": _build_module(
				"platform_core.shell.collection",
				read_list=None,
				read_list_query=None,
				read_query=None,
				read_summary=None,
			),
			"platform_core.shell.list_export": _build_module(
				"platform_core.shell.list_export", export_list=None, read_query=None
			),
		}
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
						"platform_core.identity.support_session",
						"platform_core.identity.doctype.plt_support_session.plt_support_session",
						"platform_core.audit_history",
						"platform_core.version_check",
						"platform_core.shell.record_edit",
						"platform_core.api.collection",
						"platform_core.subscription",
					}
				]:
					del sys.modules[mod_key]
				support_mod = importlib.import_module("platform_core.identity.support_session")
				support_mod._OPENER = SimpleNamespace(open=self._opener_open)
				support_mod.time = SimpleNamespace(time=lambda: site.epoch)
				return callback(frappe_mod, support_mod)
		finally:
			for added_path in added_paths:
				if added_path in sys.path:
					sys.path.remove(added_path)


class TestCCP229SupportSessionRecord(unittest.TestCase):
	"""End-to-end verification of CC-P229 in isolated cc-p229 trial sites."""

	def _open_approved_ticket(self, site_name: str, start_clock: datetime) -> tuple[_PressConsentHarnesses, str, str]:
		press_site = _PressConsentHarnesses(site_name=site_name, initial_clock=start_clock)
		created, _request_headers = press_site.install_and_call(
			OPERATOR_USER,
			"press-cookie-sid-op-1",
			lambda api_mod, _svc: api_mod.request_access(
				site=site_name,
				reason="CC-P229 fiktif yedekleme kaydi incelemesi",
			),
		)
		consent_name = created["name"]
		press_site.install_and_call(
			CUSTOMER_OWNER,
			"press-cookie-sid-owner-1",
			lambda api_mod, _svc: api_mod.approve_access(name=consent_name, allowed_for="3"),
		)
		opened, _ticket_headers = press_site.install_and_call(
			OPERATOR_USER,
			"press-cookie-sid-op-1",
			lambda api_mod, _svc: api_mod.open_tenant_session(name=consent_name),
		)
		return press_site, consent_name, opened["ticket"]

	def test_cc_p229_a_operator_opens_consented_session_and_persists_operator_and_scope(self) -> None:
		"""CC-P229-A: opening a consented support session writes operator iss/sub, Keycloak sid and scope."""
		start_clock = datetime(2026, 12, 26, 9, 0, 0)
		site_name = "cc-p229-a.example.test"
		press_site, consent_name, ticket = self._open_approved_ticket(site_name, start_clock)

		consent_doc = press_site.consents[consent_name]
		self.assertEqual(consent_doc.get("custom_ptr_operator_issuer"), OPERATOR_ISSUER)
		self.assertEqual(consent_doc.get("custom_ptr_operator_subject"), OPERATOR_SUBJECT)
		self.assertEqual(consent_doc.get("custom_ptr_consent_version"), 1)

		tenant_site = _TenantTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
		)
		opened_reply = tenant_site.run(
			lambda _frappe, _support_mod: importlib.import_module(
				"platform_core.api.auth"
			).start_support_session(ticket)
		)
		self.assertEqual(opened_reply["user"], SUPPORT_LOCAL_USER)
		self.assertEqual(opened_reply["expires_in"], 3 * 3600)

		saved_rows = list(tenant_site.tables[SUPPORT_SESSION_DOCTYPE].values())
		self.assertEqual(len(saved_rows), 1)
		saved = saved_rows[0]
		self.assertEqual(saved["consent"], consent_name)
		self.assertEqual(saved["consent_version"], 1)
		self.assertEqual(saved["operator_issuer"], OPERATOR_ISSUER)
		self.assertEqual(saved["operator_subject"], OPERATOR_SUBJECT)
		self.assertEqual(saved["keycloak_session_id"], KEYCLOAK_SESSION_ID)
		self.assertEqual(saved["scope"], "ToDo/CC-P229-GOREV-1")
		self.assertEqual(saved["started_at"], start_clock)
		self.assertEqual(saved["expires_at"], start_clock + timedelta(hours=3))
		self.assertIsNone(saved.get("ended_at"))
		serialized = json.dumps(saved, default=str)
		self.assertNotIn(ticket, serialized)
		self.assertNotIn("tenant-cookie-sid-1", serialized)

	def test_cc_p229_b_customer_revocation_and_expiry_write_end_time(self) -> None:
		"""CC-P229-B: customer revocation and consent expiry stamp ended_at on the support session record."""
		start_clock = datetime(2026, 12, 26, 10, 0, 0)
		revocation_site_name = "cc-p229-b-iptal.example.test"
		press_site, consent_name, ticket = self._open_approved_ticket(revocation_site_name, start_clock)
		tenant_site = _TenantTrialSite(
			site_name=revocation_site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
		)
		tenant_site.run(lambda _frappe, support_mod: support_mod.start(ticket))

		tenant_site.advance(120)
		tenant_site.run(
			lambda _frappe, support_mod: support_mod.check_request(),
			user=SUPPORT_LOCAL_USER,
			sid="tenant-cookie-sid-1",
			path="/api/resource/ToDo/CC-P229-GOREV-1",
			method="GET",
		)
		active_row = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE].values()))
		self.assertIsNone(active_row.get("ended_at"))

		tenant_site.advance(180)
		press_site.install_and_call(
			CUSTOMER_OWNER,
			"press-cookie-sid-owner-1",
			lambda api_mod, _svc: api_mod.revoke_access(name=consent_name),
		)
		expected_revoked_end = tenant_site.current_datetime()
		with self.assertRaises(PermissionError):
			tenant_site.run(
				lambda _frappe, support_mod: support_mod.check_request(),
				user=SUPPORT_LOCAL_USER,
				sid="tenant-cookie-sid-1",
				path="/api/resource/ToDo/CC-P229-GOREV-1",
				method="GET",
			)
		revoked_row = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE].values()))
		self.assertEqual(revoked_row["ended_at"], expected_revoked_end)
		self.assertEqual(tenant_site.deleted_sessions, [("tenant-cookie-sid-1", "Support consent revoked")])

		# Separate isolated cc-p229 trial site for consent expiry.
		expiry_site_name = "cc-p229-b-sure.example.test"
		expiry_press, _expiry_consent, expiry_ticket = self._open_approved_ticket(expiry_site_name, start_clock)
		expiry_tenant = _TenantTrialSite(
			site_name=expiry_site_name,
			press_harness=expiry_press,
			initial_epoch=start_clock.timestamp(),
		)
		expiry_tenant.run(lambda _frappe, support_mod: support_mod.start(expiry_ticket))
		expiry_tenant.advance(3 * 3600)
		# Simulate Redis credential eviction at TTL while deadline/record history keys survive.
		expiry_tenant.cache.delete_value("plt_support_session:sid:tenant-cookie-sid-1")
		expected_expired_end = expiry_tenant.current_datetime()
		with self.assertRaises(PermissionError):
			expiry_tenant.run(
				lambda _frappe, support_mod: support_mod.check_request(),
				user=SUPPORT_LOCAL_USER,
				sid="tenant-cookie-sid-1",
				path="/api/resource/ToDo/CC-P229-GOREV-1",
				method="GET",
			)
		expired_row = next(iter(expiry_tenant.tables[SUPPORT_SESSION_DOCTYPE].values()))
		self.assertEqual(expired_row["ended_at"], expected_expired_end)
		self.assertEqual(expiry_tenant.deleted_sessions, [("tenant-cookie-sid-1", "Support consent expired")])

	def test_cc_p229_c_administrator_cannot_modify_rename_delete_or_forge_record(self) -> None:
		"""CC-P229-C: PLT Support Session is an immutable audit type; admin edits and deletes are refused."""
		start_clock = datetime(2026, 12, 26, 11, 0, 0)
		site_name = "cc-p229-c.example.test"
		press_site, _consent_name, ticket = self._open_approved_ticket(site_name, start_clock)
		tenant_site = _TenantTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
		)
		tenant_site.run(lambda _frappe, support_mod: support_mod.start(ticket))
		record_name, before_tamper = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE].items()))
		frozen_before = copy.deepcopy(before_tamper)

		def attempt_tamper(frappe_mod, _support_mod) -> None:
			from platform_core import version_check
			from platform_core.api import collection
			from platform_core.audit_history import CORE_AUDIT_DOCTYPES, AuditHistory

			self.assertIn(SUPPORT_SESSION_DOCTYPE, CORE_AUDIT_DOCTYPES)
			self.assertTrue(AuditHistory.for_runtime(frappe_mod).is_audit_doctype(SUPPORT_SESSION_DOCTYPE))

			frappe_mod.form_dict.update(
				doctype=SUPPORT_SESSION_DOCTYPE,
				name=record_name,
				values={"scope": "ToDo/BASKA-KAYIT"},
				version=str(before_tamper["modified"]),
			)
			with self.assertRaises(PermissionError):
				collection.save_record()

			with self.assertRaises(PermissionError):
				version_check.update_with_version(
					SUPPORT_SESSION_DOCTYPE,
					record_name,
					version=str(before_tamper["modified"]),
					values={"scope": "ToDo/BASKA-KAYIT"},
				)

			loaded = frappe_mod.get_doc(SUPPORT_SESSION_DOCTYPE, record_name)
			loaded.scope = "ToDo/BASKA-KAYIT"
			with self.assertRaises(PermissionError):
				loaded.save()

			loaded_for_rename = frappe_mod.get_doc(SUPPORT_SESSION_DOCTYPE, record_name)
			with self.assertRaises(PermissionError):
				loaded_for_rename.before_rename("old", "new")

			loaded_for_delete = frappe_mod.get_doc(SUPPORT_SESSION_DOCTYPE, record_name)
			with self.assertRaises(PermissionError):
				loaded_for_delete.delete()

			forged = frappe_mod.get_doc(
				{
					"doctype": SUPPORT_SESSION_DOCTYPE,
					"consent": "SA-SAHTE-1",
					"consent_version": 1,
					"operator_issuer": OPERATOR_ISSUER,
					"operator_subject": OPERATOR_SUBJECT,
					"keycloak_session_id": KEYCLOAK_SESSION_ID,
					"scope": "ToDo/CC-P229-GOREV-1",
					"started_at": start_clock,
					"expires_at": start_clock + timedelta(hours=1),
				}
			)
			with self.assertRaises(PermissionError):
				forged.insert()

		for admin_actor in ("Administrator", TENANT_ADMIN_USER):
			with self.subTest(admin_actor=admin_actor):
				tenant_site.run(attempt_tamper, user=admin_actor, sid="admin-sid-1")

		self.assertEqual(list(tenant_site.tables[SUPPORT_SESSION_DOCTYPE]), [record_name])
		self.assertEqual(tenant_site.tables[SUPPORT_SESSION_DOCTYPE][record_name], frozen_before)

	def test_doctype_definition_hooks_and_press_custom_fields_exist(self) -> None:
		"""Verify on-disk DocType schema, AI write closure, and Press Support Access operator fields."""
		self.assertTrue(SUPPORT_SESSION_JSON.is_file(), "PLT Support Session DocType JSON is missing")
		definition = json.loads(SUPPORT_SESSION_JSON.read_text(encoding="utf-8"))
		self.assertEqual(definition["name"], SUPPORT_SESSION_DOCTYPE)
		self.assertEqual(definition["module"], "Identity")
		fields = {entry["fieldname"]: entry for entry in definition["fields"]}
		for required_field in (
			"consent",
			"consent_version",
			"operator_issuer",
			"operator_subject",
			"keycloak_session_id",
			"scope",
			"started_at",
			"expires_at",
			"ended_at",
		):
			self.assertIn(required_field, fields)
			self.assertEqual(fields[required_field].get("read_only"), 1)
			self.assertTrue(fields[required_field].get("description", "").strip())

		for perm in definition.get("permissions", ()):
			self.assertEqual(perm.get("create", 0), 0)
			self.assertEqual(perm.get("write", 0), 0)
			self.assertEqual(perm.get("delete", 0), 0)

		hooks_tree = ast.parse((PACKAGE / "hooks.py").read_text(encoding="utf-8"))
		closed_doctypes: list[str] = []
		for stmt in hooks_tree.body:
			if isinstance(stmt, ast.Assign) and [ast.unparse(t) for t in stmt.targets] == ["ai_write_closed_doctypes"]:
				closed_doctypes = ast.literal_eval(stmt.value)
		self.assertIn(SUPPORT_SESSION_DOCTYPE, closed_doctypes)

		press_custom = json.loads(PRESS_SUPPORT_CUSTOM_JSON.read_text(encoding="utf-8"))
		press_fields = {entry["fieldname"]: entry for entry in press_custom["custom_fields"]}
		self.assertIn("custom_ptr_operator_issuer", press_fields)
		self.assertIn("custom_ptr_operator_subject", press_fields)
		self.assertEqual(press_fields["custom_ptr_operator_issuer"]["read_only"], 1)
		self.assertEqual(press_fields["custom_ptr_operator_subject"]["read_only"], 1)

	def test_support_session_service_accepts_constructor_injected_collaborators(self) -> None:
		"""SupportSessionService takes its press caller, store and clocks via its constructor."""
		start_clock = datetime(2026, 12, 26, 12, 0, 0)
		site_name = "cc-p229-oop.example.test"
		press_site, consent_name, _unused_ticket = self._open_approved_ticket(site_name, start_clock)
		tenant_site = _TenantTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
		)
		recorded_openings: list[object] = []
		recorded_endings: list[tuple[str | None, datetime]] = []

		class InMemorySessionStore:
			def record_start(self, opening) -> str:
				recorded_openings.append(opening)
				return "mem-sup-0001"

			def record_end(self, record_name: str | None, ended_at: datetime) -> None:
				recorded_endings.append((record_name, ended_at))

		def exercise(_frappe_mod, support_mod) -> None:
			fake_ticket = "t" * 43
			fake_session_key = "k" * 43

			def fake_press(method_name: str, payload: dict) -> dict:
				if method_name.endswith("redeem_tenant_session"):
					return {
						"consent": consent_name,
						"consent_version": 1,
						"operator_issuer": OPERATOR_ISSUER,
						"operator_subject": OPERATOR_SUBJECT,
						"keycloak_session_id": KEYCLOAK_SESSION_ID,
						"site": site_name,
						"expires_in": 900,
						"session_key": fake_session_key,
					}
				raise support_mod._ConsentRevokedError

			service = support_mod.SupportSessionService(
				press_caller=fake_press,
				session_store=InMemorySessionStore(),  # type: ignore[arg-type]
				clock=lambda: tenant_site.epoch,
				moment_clock=lambda epoch: datetime.fromtimestamp(epoch),
			)
			started = service.start(fake_ticket)
			self.assertEqual(started, {"user": SUPPORT_LOCAL_USER, "expires_in": 900})
			self.assertEqual(len(recorded_openings), 1)
			tenant_site.advance(60)
			with self.assertRaises(PermissionError):
				service.check_request()
			self.assertEqual(recorded_endings, [("mem-sup-0001", tenant_site.current_datetime())])

		tenant_site.run(exercise)


if __name__ == "__main__":
	unittest.main()
