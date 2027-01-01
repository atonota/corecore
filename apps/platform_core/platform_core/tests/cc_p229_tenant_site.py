# SPDX-License-Identifier: MIT
"""CC-P229: isolated tenant trial site running the real `platform_core` auth, hooks and audit guards."""

from __future__ import annotations

import copy
import importlib
import importlib.util
import io
import json
import sys
import types
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

from platform_core.tests.cc_p229_press_harness import _PressConsentHarnesses
from platform_core.tests.cc_p229_trial_doubles import (
	APPROVED_SCOPE_RECORD,
	PACKAGE,
	REPO_ROOT,
	SUPPORT_LOCAL_USER,
	SUPPORT_SESSION_DOCTYPE,
	SUPPORT_SESSION_JSON,
	TENANT_ADMIN_USER,
	_AttrDict,
	_build_module,
	_HttpReply,
	_TrialCache,
)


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
