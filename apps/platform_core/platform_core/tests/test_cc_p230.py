# SPDX-License-Identifier: MIT
"""CC-P230: split support access into distinct view, follow, control and impersonate scopes (SA-42).

Expected behaviour from task CC-P230 (SA-42) and `contracts/press_tr-support.openapi.yaml`:

- Four support scopes are defined separately: `view`, `follow`, `control` and `impersonate`.
- Each scope requires its own separate customer consent record and its own bounded duration.
- Both Press and the tenant site check the consent and its exact scope on every request.
- `view` access never escalates to administrator access.
- `control` and `impersonate` remain closed and are rejected on the server with HTTP 403.
- Screen sharing and live/realtime socket connections remain closed.
- CC-P230-A: an operator holds only `view` consent on an isolated `cc-p230` trial site; reading the
  approved record succeeds, while every write operation returns HTTP 403.
- CC-P230-B: the `view` consent expires; the next request returns HTTP 403, terminates the session
  and stamps `ended_at` on `PLT Support Session`.
- CC-P230-C: an operator requests the `control` (or `impersonate`) scope; the server rejects the
  request with HTTP 403.
"""

from __future__ import annotations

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
CONTRACT_PATH = REPO_ROOT / "contracts" / "press_tr-support.openapi.yaml"
SUPPORT_SESSION_DOCTYPE = "PLT Support Session"
SUPPORT_SESSION_JSON = (
	PACKAGE / "identity" / "doctype" / "plt_support_session" / "plt_support_session.json"
)

OPERATOR_USER = "destek.operator@cc-p230.example.test"
OPERATOR_ISSUER = "https://kimlik.cc-p230.example.test/realms/platform"
OPERATOR_SUBJECT = "00000000-0000-4000-8000-000000230a01"
KEYCLOAK_SESSION_ID = "00000000-0000-4000-8000-00000023051d"
CUSTOMER_OWNER = "musteri.sahip@cc-p230.example.test"
TENANT_ADMIN_USER = "yonetici@cc-p230.example.test"
SUPPORT_LOCAL_USER = "support-session@cc-p230.example.test"
APPROVED_TARGET = {"doctype": "ToDo", "name": "CC-P230-GOREV-1"}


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
	"""Isolated site-scoped cache double for Press and cc-p230 tenant trial sites."""

	def __init__(self, site_name: str) -> None:
		self._site_name = site_name
		self.entries: dict[str, object] = {}
		self.lifetimes: dict[str, int | None] = {}

	def make_key(self, raw_key: str) -> str:
		return f"{self._site_name}|{raw_key}"

	def set_value(self, raw_key: str, stored_entry: object, expires_in_sec: int | None = None) -> None:
		scoped = self.make_key(raw_key)
		self.entries[scoped] = copy.deepcopy(stored_entry)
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


class _PressTrialHarness:
	"""In-memory Press trial harness invoking real `press_tr.api.support` and `press_tr.support`."""

	def __init__(self, *, site_name: str, initial_clock: datetime) -> None:
		self.site_name = site_name
		self.now = initial_clock
		self.cache = _TrialCache("press.cc-p230.example.test")
		self.consents: dict[str, _AttrDict] = {}
		self.comments: list[dict[str, object]] = []
		self.sites: dict[str, _AttrDict] = {
			site_name: _AttrDict(name=site_name, team="cc-p230-musteri-takim", status="Active")
		}
		self.teams: dict[str, str] = {"cc-p230-musteri-takim": CUSTOMER_OWNER}
		self.identity_links: dict[str, _AttrDict] = {
			OPERATOR_USER: _AttrDict(
				name="ptr-link-cc-p230-op",
				user=OPERATOR_USER,
				issuer=OPERATOR_ISSUER,
				subject=OPERATOR_SUBJECT,
			)
		}
		self.keycloak_sessions: dict[str, _AttrDict] = {
			"ptr-kc-map-230": _AttrDict(
				name="ptr-kc-map-230",
				identity_link="ptr-link-cc-p230-op",
				keycloak_sid=KEYCLOAK_SESSION_ID,
				press_sid="press-cookie-sid-230-op",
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
				self._prior = prior
				for field_key, field_entry in fields.items():
					if field_key == "resources":
						self.resources = [SimpleNamespace(**entry) for entry in field_entry]
					else:
						setattr(self, field_key, field_entry)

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
					"custom_ptr_support_scope",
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
				self.name = getattr(self, "name", None) or f"SA-CC-P230-{harness._counter:04d}"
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
		press_utils = _build_module("press.utils", get_current_team=lambda: "cc-p230-destek-takim")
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
	"""Isolated cc-p230 tenant Frappe site running real `platform_core` auth and support session guards."""

	def __init__(self, *, site_name: str, press_harness: _PressTrialHarness, initial_epoch: float) -> None:
		self.site_name = site_name
		self.press_harness = press_harness
		self.epoch = initial_epoch
		self.cache = _TrialCache(site_name)
		self.tables: dict[str, dict[str, _AttrDict]] = {
			SUPPORT_SESSION_DOCTYPE: {},
			"ToDo": {
				"CC-P230-GOREV-1": _AttrDict(
					doctype="ToDo",
					name="CC-P230-GOREV-1",
					description="CC-P230 kurgusal deneme kaydi",
					status="Open",
				)
			},
		}
		self.deleted_sessions: list[tuple[str, str | None]] = []
		self.users: dict[str, dict[str, object]] = {
			SUPPORT_LOCAL_USER: {"enabled": 1, "roles": ["PLT Support Session"]},
			TENANT_ADMIN_USER: {"enabled": 1, "roles": ["System Manager", "Tenant Admin"]},
			"Administrator": {"enabled": 1, "roles": ["Administrator", "System Manager"]},
		}
		self.custom_records_override: dict[str, object] | None = None
		self._id_seq = 0
		self._cookie_seq = 0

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

	def dispatch_http(
		self,
		*,
		method: str,
		path: str,
		user: str = SUPPORT_LOCAL_USER,
		sid: str = "tenant-cookie-sid-1",
		form_fields: dict[str, object] | None = None,
	) -> tuple[int, dict[str, object]]:
		"""Simulate Frappe HTTP request dispatch running the real `check_request` auth hook first."""

		def handle_request(frappe_mod, support_mod):
			if form_fields:
				frappe_mod.form_dict.update(copy.deepcopy(form_fields))
			support_mod.check_request()
			if method == "GET" and path.startswith("/api/resource/"):
				parts = path.removeprefix("/api/resource/").split("/")
				if len(parts) == 2:
					loaded = frappe_mod.get_doc(parts[0], parts[1])
					return 200, {"data": loaded.as_dict()}
			if method == "GET" and path.startswith("/api/v2/document/") and path.endswith("/activity"):
				parts = path.removeprefix("/api/v2/document/").removesuffix("/activity").split("/")
				if len(parts) == 2:
					loaded = frappe_mod.get_doc(parts[0], parts[1])
					return 200, {"data": {"doctype": parts[0], "name": loaded.name, "activity": []}}
			if method == "GET" and path == "/api/method/frappe.desk.form.load.get_docinfo":
				target_dt = str(frappe_mod.form_dict.get("doctype", ""))
				target_id = str(frappe_mod.form_dict.get("name", ""))
				loaded = frappe_mod.get_doc(target_dt, target_id)
				return 200, {"docinfo": {"doctype": target_dt, "name": loaded.name, "comments": []}}
			return 200, {"ok": True}

		try:
			return self.run(handle_request, user=user, sid=sid, path=path, method=method)
		except PermissionError as denied:
			status_code = int(getattr(denied, "http_status_code", 403))
			return status_code, {"exc_type": "PermissionError"}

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
				for field_key, field_entry in (initial or {}).items():
					setattr(self, field_key, field_entry)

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
					field_key: copy.deepcopy(field_entry)
					for field_key, field_entry in vars(self).items()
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
					self.name = f"plt-sup-230-{site._id_seq:04d}"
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
				for col, entry_val in fieldname.items():
					row[col] = copy.deepcopy(entry_val)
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
			site._cookie_seq += 1
			frappe_mod.local.session.user = login_user
			frappe_mod.local.session.sid = f"tenant-cookie-sid-{site._cookie_seq}"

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

		consent_names = list(self.press_harness.consents) or ["SA-CC-P230-0001"]
		record_map = (
			copy.deepcopy(self.custom_records_override)
			if self.custom_records_override is not None
			else {consent_id: dict(APPROVED_TARGET) for consent_id in consent_names}
		)
		conf_dict = _AttrDict(
			support_press_url="https://press.cc-p230.internal.test",
			support_session_user=SUPPORT_LOCAL_USER,
			support_session_records=record_map,
			keycloak_organization_id="00000000-0000-4000-8000-000000230000",
		)

		frappe_mod = FrappeStandIn("frappe")
		frappe_mod.__path__ = []
		frappe_mod.__dict__.update(
			local=local_ns,
			conf=conf_dict,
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


class TestCCP230SupportScopes(unittest.TestCase):
	"""End-to-end verification of CC-P230 (SA-42) in isolated cc-p230 trial sites."""

	def _request_approve_and_open_ticket(
		self,
		press_site: _PressTrialHarness,
		*,
		site_name: str,
		scope: str = "view",
		allowed_for: str = "3",
		reason: str = "CC-P230 kurgusal destek incelemesi",
	) -> tuple[str, str]:
		created, _req_headers = press_site.install_and_call(
			OPERATOR_USER,
			"press-cookie-sid-230-op",
			lambda api_mod, _svc: api_mod.request_access(
				site=site_name,
				reason=reason,
				scope=scope,
			),
		)
		self.assertEqual(created.get("scope"), scope)
		consent_name = created["name"]
		approved, _app_headers = press_site.install_and_call(
			CUSTOMER_OWNER,
			"press-cookie-sid-230-owner",
			lambda api_mod, _svc: api_mod.approve_access(name=consent_name, allowed_for=allowed_for),
		)
		self.assertEqual(approved.get("scope"), scope)
		opened, _open_headers = press_site.install_and_call(
			OPERATOR_USER,
			"press-cookie-sid-230-op",
			lambda api_mod, _svc: api_mod.open_tenant_session(name=consent_name),
		)
		self.assertEqual(opened.get("scope"), scope)
		return consent_name, opened["ticket"]

	def test_cc_p230_a_view_only_consent_allows_record_read_and_denies_writes_with_403(self) -> None:
		"""CC-P230-A: operator with view-only consent reads approved record; writes and admin escalation get 403."""
		start_clock = datetime(2026, 12, 27, 9, 0, 0)
		site_name = "cc-p230-a.example.test"
		press_site = _PressTrialHarness(site_name=site_name, initial_clock=start_clock)
		consent_name, ticket = self._request_approve_and_open_ticket(
			press_site,
			site_name=site_name,
			scope="view",
			allowed_for="3",
		)

		tenant_site = _TenantTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
		)
		started_reply = tenant_site.run(
			lambda _frappe, _support_mod: importlib.import_module(
				"platform_core.api.auth"
			).start_support_session(ticket)
		)
		self.assertEqual(started_reply, {"user": SUPPORT_LOCAL_USER, "expires_in": 3 * 3600})

		# Reading the approved record succeeds under view consent.
		read_status, read_payload = tenant_site.dispatch_http(
			method="GET",
			path="/api/resource/ToDo/CC-P230-GOREV-1",
			sid="tenant-cookie-sid-1",
		)
		self.assertEqual(read_status, 200)
		self.assertEqual(read_payload["data"]["name"], "CC-P230-GOREV-1")
		self.assertEqual(read_payload["data"]["description"], "CC-P230 kurgusal deneme kaydi")

		# Every write method and RPC mutation returns HTTP 403 while view consent is active.
		for write_method, write_path, write_fields in (
			("PUT", "/api/resource/ToDo/CC-P230-GOREV-1", {"description": "yetkisiz degisiklik"}),
			("PATCH", "/api/resource/ToDo/CC-P230-GOREV-1", {"status": "Closed"}),
			("DELETE", "/api/resource/ToDo/CC-P230-GOREV-1", None),
			("POST", "/api/resource/ToDo", {"description": "yeni kayit"}),
			(
				"POST",
				"/api/method/platform_core.api.collection.save_record",
				{"doctype": "ToDo", "name": "CC-P230-GOREV-1"},
			),
		):
			with self.subTest(method=write_method, path=write_path):
				status_code, error_body = tenant_site.dispatch_http(
					method=write_method,
					path=write_path,
					sid="tenant-cookie-sid-1",
					form_fields=write_fields,
				)
				self.assertEqual(status_code, 403)
				self.assertEqual(error_body["exc_type"], "PermissionError")

		# View consent does not grant follow endpoints or live socket endpoints either.
		for out_of_scope_path, extra_form in (
			("/api/v2/document/ToDo/CC-P230-GOREV-1/activity", None),
			(
				"/api/method/frappe.desk.form.load.get_docinfo",
				{"doctype": "ToDo", "name": "CC-P230-GOREV-1"},
			),
			("/api/method/frappe.realtime.get_user_info", None),
		):
			with self.subTest(path=out_of_scope_path):
				denied_status, _body = tenant_site.dispatch_http(
					method="GET",
					path=out_of_scope_path,
					sid="tenant-cookie-sid-1",
					form_fields=extra_form,
				)
				self.assertEqual(denied_status, 403)

		# Stored record was not modified by any denied write attempt.
		self.assertEqual(
			tenant_site.tables["ToDo"]["CC-P230-GOREV-1"]["description"],
			"CC-P230 kurgusal deneme kaydi",
		)

		# View permission must never escalate to administrator access on Press or Tenant.
		with self.assertRaises(PermissionError):
			press_site.install_and_call(
				OPERATOR_USER,
				"press-cookie-sid-230-op",
				lambda api_mod, _svc: api_mod.request_access(
					site=site_name,
					reason="Yonetici yetkisi denemesi",
					administrator=True,
					scope="view",
				),
			)
		tenant_site.custom_records_override = {consent_name: {"doctype": "User", "name": CUSTOMER_OWNER}}
		admin_record_status, _admin_body = tenant_site.dispatch_http(
			method="GET",
			path=f"/api/resource/User/{CUSTOMER_OWNER}",
			sid="tenant-cookie-sid-1",
		)
		self.assertEqual(admin_record_status, 403)
		tenant_site.custom_records_override = None

		# Granting Tenant Admin (or System Manager / Administrator) to support user immediately ends view session.
		tenant_site.users[SUPPORT_LOCAL_USER]["roles"] = ["PLT Support Session", "Tenant Admin"]
		escalated_status, _escalated_body = tenant_site.dispatch_http(
			method="GET",
			path="/api/resource/ToDo/CC-P230-GOREV-1",
			sid="tenant-cookie-sid-1",
		)
		self.assertEqual(escalated_status, 403)
		self.assertEqual(len(tenant_site.deleted_sessions), 1)

	def test_cc_p230_b_expired_view_consent_returns_403_and_ends_session(self) -> None:
		"""CC-P230-B: once view consent expires, the next request returns 403 and terminates the session."""
		start_clock = datetime(2026, 12, 27, 10, 0, 0)
		site_name = "cc-p230-b.example.test"
		press_site = _PressTrialHarness(site_name=site_name, initial_clock=start_clock)
		_consent_name, ticket = self._request_approve_and_open_ticket(
			press_site,
			site_name=site_name,
			scope="view",
			allowed_for="3",
		)
		tenant_site = _TenantTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
		)
		tenant_site.run(
			lambda _frappe, _support_mod: importlib.import_module(
				"platform_core.api.auth"
			).start_support_session(ticket)
		)

		tenant_site.advance(1800)
		before_expiry_status, _before_body = tenant_site.dispatch_http(
			method="GET",
			path="/api/resource/ToDo/CC-P230-GOREV-1",
			sid="tenant-cookie-sid-1",
		)
		self.assertEqual(before_expiry_status, 200)
		session_row = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE].values()))
		self.assertIsNone(session_row.get("ended_at"))

		# Advance to exact 3-hour expiry boundary.
		tenant_site.advance(3 * 3600 - 1800)
		expected_end_moment = tenant_site.current_datetime()
		expired_status, expired_body = tenant_site.dispatch_http(
			method="GET",
			path="/api/resource/ToDo/CC-P230-GOREV-1",
			sid="tenant-cookie-sid-1",
		)
		self.assertEqual(expired_status, 403)
		self.assertEqual(expired_body["exc_type"], "PermissionError")
		self.assertEqual(tenant_site.deleted_sessions, [("tenant-cookie-sid-1", "Support consent expired")])
		updated_row = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE].values()))
		self.assertEqual(updated_row["ended_at"], expected_end_moment)
		self.assertIsNone(tenant_site.cache.get_value("plt_support_session:sid:tenant-cookie-sid-1"))

	def test_cc_p230_c_operator_requesting_control_scope_is_rejected(self) -> None:
		"""CC-P230-C: control and impersonate scopes remain closed and are rejected on the server."""
		start_clock = datetime(2026, 12, 27, 11, 0, 0)
		site_name = "cc-p230-c.example.test"
		press_site = _PressTrialHarness(site_name=site_name, initial_clock=start_clock)

		for closed_or_invalid_scope in (
			"control",
			"impersonate",
			"view,follow",
			["view", "follow"],
			"",
			"screen_share",
		):
			with self.subTest(scope=closed_or_invalid_scope):
				with self.assertRaises(PermissionError) as caught:
					press_site.install_and_call(
						OPERATOR_USER,
						"press-cookie-sid-230-op",
						lambda api_mod, _svc, candidate=closed_or_invalid_scope: api_mod.request_access(
							site=site_name,
							reason="CC-P230 kapali kapsam istegi",
							scope=candidate,  # type: ignore[arg-type]
						),
					)
				self.assertEqual(getattr(caught.exception, "http_status_code", 403), 403)

		self.assertEqual(press_site.consents, {})

		# Even if a forged Press reply attempted to open a tenant session with control or impersonate,
		# the tenant site refuses it before logging in or persisting PLT Support Session.
		tenant_site = _TenantTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
		)

		def verify_tenant_refuses_closed_scopes(_frappe_mod, support_mod) -> None:
			for closed_scope in ("control", "impersonate"):
				service = support_mod.SupportSessionService(
					press_caller=lambda _method, _payload, chosen=closed_scope: {
						"consent": "SA-CC-P230-0001",
						"consent_version": 1,
						"scope": chosen,
						"operator_issuer": OPERATOR_ISSUER,
						"operator_subject": OPERATOR_SUBJECT,
						"keycloak_session_id": KEYCLOAK_SESSION_ID,
						"site": site_name,
						"expires_in": 900,
						"session_key": "k" * 43,
					},
					clock=lambda: tenant_site.epoch,
					moment_clock=lambda epoch: datetime.fromtimestamp(epoch),
				)
				with self.assertRaises(PermissionError):
					service.start("t" * 43)

		tenant_site.run(verify_tenant_refuses_closed_scopes)
		self.assertEqual(tenant_site.tables[SUPPORT_SESSION_DOCTYPE], {})

	def test_cc_p230_view_and_follow_have_separate_consents_separate_durations_and_disjoint_routes(self) -> None:
		"""View and follow take separate consents and separate durations; live sockets stay closed."""
		start_clock = datetime(2026, 12, 27, 12, 0, 0)
		site_name = "cc-p230-takip.example.test"
		press_site = _PressTrialHarness(site_name=site_name, initial_clock=start_clock)

		view_consent, view_ticket = self._request_approve_and_open_ticket(
			press_site,
			site_name=site_name,
			scope="view",
			allowed_for="3",
			reason="CC-P230 kayit goruntuleme rizasi",
		)
		follow_consent, follow_ticket = self._request_approve_and_open_ticket(
			press_site,
			site_name=site_name,
			scope="follow",
			allowed_for="6",
			reason="CC-P230 islem adimi takip rizasi",
		)
		self.assertNotEqual(view_consent, follow_consent)
		self.assertEqual(
			press_site.consents[view_consent]["access_allowed_till"],
			start_clock + timedelta(hours=3),
		)
		self.assertEqual(
			press_site.consents[follow_consent]["access_allowed_till"],
			start_clock + timedelta(hours=6),
		)

		tenant_site = _TenantTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
		)
		started_view = tenant_site.run(
			lambda _frappe, _support_mod: importlib.import_module(
				"platform_core.api.auth"
			).start_support_session(view_ticket)
		)
		self.assertEqual(started_view["expires_in"], 3 * 3600)

		started_follow = tenant_site.run(
			lambda _frappe, _support_mod: importlib.import_module(
				"platform_core.api.auth"
			).start_support_session(follow_ticket)
		)
		self.assertEqual(started_follow["expires_in"], 6 * 3600)

		# Follow session (sid 2) allows read-only activity tracking of the approved record,
		# but denies raw record snapshot read, writes, and live/realtime sockets.
		activity_status, activity_body = tenant_site.dispatch_http(
			method="GET",
			path="/api/v2/document/ToDo/CC-P230-GOREV-1/activity",
			sid="tenant-cookie-sid-2",
		)
		self.assertEqual(activity_status, 200)
		self.assertEqual(activity_body["data"]["name"], "CC-P230-GOREV-1")

		docinfo_status, _docinfo_body = tenant_site.dispatch_http(
			method="GET",
			path="/api/method/frappe.desk.form.load.get_docinfo",
			sid="tenant-cookie-sid-2",
			form_fields={"doctype": "ToDo", "name": "CC-P230-GOREV-1"},
		)
		self.assertEqual(docinfo_status, 200)

		raw_view_under_follow, _unused_body = tenant_site.dispatch_http(
			method="GET",
			path="/api/resource/ToDo/CC-P230-GOREV-1",
			sid="tenant-cookie-sid-2",
		)
		self.assertEqual(raw_view_under_follow, 403)

		write_under_follow, _unused_write = tenant_site.dispatch_http(
			method="PUT",
			path="/api/resource/ToDo/CC-P230-GOREV-1",
			sid="tenant-cookie-sid-2",
			form_fields={"status": "Closed"},
		)
		self.assertEqual(write_under_follow, 403)

		realtime_under_follow, _unused_rt = tenant_site.dispatch_http(
			method="GET",
			path="/api/method/frappe.realtime.get_user_info",
			sid="tenant-cookie-sid-2",
		)
		self.assertEqual(realtime_under_follow, 403)

		# After 3 hours, the view session expires and terminates, while the 6-hour follow session stays valid.
		tenant_site.advance(3 * 3600)
		expired_view_status, _expired_view_body = tenant_site.dispatch_http(
			method="GET",
			path="/api/resource/ToDo/CC-P230-GOREV-1",
			sid="tenant-cookie-sid-1",
		)
		self.assertEqual(expired_view_status, 403)

		still_active_follow_status, _follow_body = tenant_site.dispatch_http(
			method="GET",
			path="/api/v2/document/ToDo/CC-P230-GOREV-1/activity",
			sid="tenant-cookie-sid-2",
		)
		self.assertEqual(still_active_follow_status, 200)

		# After 3 more hours (total 6 hours), the follow session also expires and terminates.
		tenant_site.advance(3 * 3600)
		expired_follow_status, _expired_follow_body = tenant_site.dispatch_http(
			method="GET",
			path="/api/v2/document/ToDo/CC-P230-GOREV-1/activity",
			sid="tenant-cookie-sid-2",
		)
		self.assertEqual(expired_follow_status, 403)
		self.assertEqual(
			tenant_site.deleted_sessions,
			[
				("tenant-cookie-sid-1", "Support consent expired"),
				("tenant-cookie-sid-2", "Support consent expired"),
			],
		)

	def test_cc_p230_openapi_contract_lists_four_scopes_and_active_subset(self) -> None:
		"""Verify `contracts/press_tr-support.openapi.yaml` defines all four scopes and closed rules."""
		contract_text = CONTRACT_PATH.read_text(encoding="utf-8")
		self.assertIn("enum: [view, follow, control, impersonate]", contract_text)
		self.assertIn("enum: [view, follow]", contract_text)
		self.assertIn("SupportScope:", contract_text)
		self.assertIn("ActiveSupportScope:", contract_text)
		if importlib.util.find_spec("yaml") is not None:
			import yaml

			parsed = yaml.safe_load(contract_text)
			schemas = parsed["components"]["schemas"]
			self.assertEqual(
				schemas["SupportScope"]["enum"],
				["view", "follow", "control", "impersonate"],
			)
			self.assertEqual(
				schemas["ActiveSupportScope"]["enum"],
				["view", "follow"],
			)
			request_props = parsed["paths"]["/api/method/press_tr.api.support.request_access"]["post"][
				"requestBody"
			]["content"]["application/json"]["schema"]["properties"]
			self.assertIn("scope", request_props)
			redeem_required = parsed["paths"]["/api/method/press_tr.api.support.redeem_tenant_session"][
				"post"
			]["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["message"][
				"required"
			]
			self.assertIn("scope", redeem_required)
			check_required = parsed["paths"]["/api/method/press_tr.api.support.check_tenant_session"][
				"post"
			]["responses"]["200"]["content"]["application/json"]["schema"]["properties"]["message"][
				"required"
			]
			self.assertIn("scope", check_required)


if __name__ == "__main__":
	unittest.main()
