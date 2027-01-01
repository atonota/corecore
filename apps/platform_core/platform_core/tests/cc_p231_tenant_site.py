# SPDX-License-Identifier: MIT
"""CC-P231 isolated tenant trial site that runs `platform_core` impersonation code."""

from __future__ import annotations

import ast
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

from platform_core.tests.cc_p231_press_harness import (
	FIXTURES_DIR,
	HOOKS_PATH,
	PACKAGE,
	REPO_ROOT,
	SECOND_MEMBER_USER,
	SUPPORT_LOCAL_USER,
	SUPPORT_SESSION_DOCTYPE,
	SUPPORT_SESSION_JSON,
	SUPPORT_SESSION_ROLE,
	SYSTEM_MANAGER_USER,
	TARGET_MEMBER_USER,
	TENANT_ADMIN_USER,
	_AttrDict,
	_HttpReply,
	_PressConsentHarness,
	_TrialCache,
	_build_module,
)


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
