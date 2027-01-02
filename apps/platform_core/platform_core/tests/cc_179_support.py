# SPDX-License-Identifier: MIT
"""CC-179 test support: framework stand-ins, product module loading and isolated trial areas.

`test_cc_179.py` imports these helpers. Each trial area has its own company site, user, records and
constructor-injected idempotency service. No real key, external server or customer record is used.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import types
import unittest
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


def _build_module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class _StandInValidationError(Exception):
	http_status_code = 417


class _StandInPermissionError(Exception):
	http_status_code = 403


class _StandInDoesNotExistError(_StandInValidationError):
	http_status_code = 404


class _StandInDuplicateEntryError(Exception):
	pass


class _StandInQueryTimeoutError(Exception):
	pass


class _StandInQueryDeadlockError(Exception):
	pass


class _StandInDocument:
	"""Minimal stand-in for `frappe.model.document.Document` when no bench is installed."""


def _stand_in_modules() -> dict[str, types.ModuleType]:
	"""Framework stand-ins used only when `frappe` is not installed in the Python environment."""

	def passthrough_decorator(*_args, **_kwargs):
		return lambda function: function

	@contextmanager
	def fake_savepoint(*_args, **_kwargs):
		yield

	@contextmanager
	def fake_filelock(*_args, **_kwargs):
		yield

	def add_to_date(base_dt, *, seconds: int = 0, hours: int = 0):
		anchor = base_dt or datetime(2026, 12, 25, 9, 0, 0)
		return anchor + timedelta(seconds=seconds, hours=hours)

	def stand_in_throw(message: str, exc=_StandInValidationError):
		raise exc(message)

	frappe_mod = _build_module(
		"frappe",
		whitelist=passthrough_decorator,
		_=lambda text, context=None: text,
		ValidationError=_StandInValidationError,
		PermissionError=_StandInPermissionError,
		DoesNotExistError=_StandInDoesNotExistError,
		DuplicateEntryError=_StandInDuplicateEntryError,
		QueryTimeoutError=_StandInQueryTimeoutError,
		QueryDeadlockError=_StandInQueryDeadlockError,
		local=SimpleNamespace(
			site="cc-179-standin.example.test",
			request=None,
			form_dict={},
			response={},
			response_headers={},
			flags=SimpleNamespace(mute_messages=False),
			session=SimpleNamespace(user="Guest"),
		),
		response={},
		flags=SimpleNamespace(mute_messages=False),
		session=SimpleNamespace(user="Guest"),
		form_dict={},
		conf={},
		whitelisted=[],
		allowed_http_methods_for_whitelisted_func={},
		only_for=lambda *_roles: None,
		is_whitelisted=lambda _fn: None,
		get_newargs=lambda fn, kwargs: {
			param: val
			for param, val in kwargs.items()
			if param in fn.__code__.co_varnames[: fn.__code__.co_argcount]
		},
		parse_json=lambda raw: __import__("json").loads(raw),
		throw=stand_in_throw,
	)
	platform_pkg = _build_module("platform_core")
	platform_pkg.__path__ = [str(PACKAGE)]
	api_pkg = _build_module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	access_pkg = _build_module(
		"platform_core.access",
		ai_action_log=SimpleNamespace(),
		explain=SimpleNamespace(),
		field_level=SimpleNamespace(),
		permission_log=SimpleNamespace(InvalidInput=_StandInValidationError),
		tenant_admin=SimpleNamespace(ROLE="Tenant Admin"),
	)
	access_pkg.__path__ = [str(PACKAGE / "access")]
	idempotency_pkg = _build_module("platform_core.idempotency")
	idempotency_pkg.__path__ = [str(PACKAGE / "idempotency")]
	shell_pkg = _build_module("platform_core.shell")
	shell_pkg.__path__ = [str(PACKAGE / "shell")]

	return {
		"frappe": frappe_mod,
		"frappe.permissions": _build_module("frappe.permissions", is_system_user=lambda: True),
		"frappe.rate_limiter": _build_module("frappe.rate_limiter", rate_limit=passthrough_decorator),
		"frappe.database": _build_module("frappe.database"),
		"frappe.database.database": _build_module("frappe.database.database", savepoint=fake_savepoint),
		"frappe.handler": _build_module("frappe.handler", is_valid_http_method=lambda _fn: True),
		"frappe.installer": _build_module("frappe.installer", update_site_config=lambda *_a, **_k: None),
		"frappe.model": _build_module("frappe.model"),
		"frappe.model.document": _build_module("frappe.model.document", Document=_StandInDocument),
		"frappe.utils": _build_module(
			"frappe.utils",
			add_to_date=add_to_date,
			get_datetime=lambda moment: moment if isinstance(moment, datetime) else datetime.fromisoformat(str(moment)),
			now_datetime=lambda: datetime(2026, 12, 25, 9, 0, 0),
			sbool=lambda raw: str(raw).lower() in {"1", "true"},
		),
		"frappe.utils.synchronization": _build_module("frappe.utils.synchronization", filelock=fake_filelock),
		"platform_core": platform_pkg,
		"platform_core.api": api_pkg,
		"platform_core.access": access_pkg,
		"platform_core.idempotency": idempotency_pkg,
		"platform_core.shell": shell_pkg,
		"platform_core.site_guard": _build_module(
			"platform_core.site_guard", verify_current_request=lambda **_kwargs: None
		),
		"platform_core.identity": _build_module("platform_core.identity", step_up=SimpleNamespace()),
		"platform_core.ai.registry": _build_module(
			"platform_core.ai.registry", app_tool_references=lambda: {}
		),
		"platform_core.shell.core_compatibility": _build_module(
			"platform_core.shell.core_compatibility",
			CoreCompatibility=object,
			core_compatibility=lambda: None,
		),
		"platform_core.shell.http": _build_module(
			"platform_core.shell.http", require_session=lambda: "member@cc-179.example.test"
		),
		"platform_core.shell.native_metadata": _build_module(
			"platform_core.shell.native_metadata", website_method_allowed=lambda _fn: True
		),
	}


def _load_product_modules():
	module_names = (
		"platform_core.idempotency.core",
		"platform_core.idempotency.write_guard",
		"platform_core.access.record_links",
		"platform_core.api.access",
		"platform_core.shell.app_modules",
		"platform_core.api.app_modules",
	)
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in module_names)
	with patch.dict(sys.modules, _stand_in_modules()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		loaded = tuple(importlib.import_module(name) for name in module_names)
		sys.modules["platform_core.access"].record_links = loaded[2]
		return loaded


(
	idempotency_core,
	write_guard,
	record_links,
	access_api,
	shell_app_modules,
	app_modules_api,
) = _load_product_modules()


class FixedTrialClock:
	"""Deterministic clock injected into `WriteIdempotencyService` through its constructor."""

	def __init__(self, start: datetime | None = None) -> None:
		self.instant = start or datetime(2026, 12, 25, 9, 0, 0)

	def now(self) -> datetime:
		return self.instant

	def advance(self, **delta_kwargs: int) -> datetime:
		self.instant = self.instant + timedelta(**delta_kwargs)
		return self.instant


class _InsertableRow:
	"""Document double that records `db_insert()` writes into an isolated trial table."""

	def __init__(self, storage: dict[str, list[dict[str, object]]], fields: dict[str, object]) -> None:
		self._storage = storage
		self._fields = dict(fields)

	def db_insert(self) -> None:
		doctype = str(self._fields["doctype"])
		self._storage.setdefault(doctype, []).append(dict(self._fields))


class RecordLinkTrialArea:
	"""Isolated cc-179 trial area driving `platform_core.api.access.create_record_link`."""

	def __init__(
		self,
		*,
		company_site: str,
		member: str,
		records: dict[str, dict[str, object]],
		service: write_guard.WriteIdempotencyService | None = None,
	) -> None:
		self.company_site = company_site
		self.member = member
		self.records = {name: dict(fields) for name, fields in records.items()}
		self.clock = FixedTrialClock()
		self.store = write_guard.InMemoryWriteIdempotencyStore()
		self.service = service or write_guard.WriteIdempotencyService(
			store=self.store, clock=self.clock
		)
		self.inserted: dict[str, list[dict[str, object]]] = {
			record_links.LINK: [],
			"Activity Log": [],
		}
		self.shareable_records: set[str] = set(self.records)
		self.last_status_code = 200
		self.last_headers: dict[str, str] = {}

	def link_rows(self) -> list[dict[str, object]]:
		return list(self.inserted[record_links.LINK])

	def audit_rows(self) -> list[dict[str, object]]:
		return list(self.inserted["Activity Log"])

	def create_link(
		self,
		*,
		doctype: str,
		name: str,
		idempotency_key: str | None = None,
		send_header: bool = True,
	) -> dict[str, object]:
		headers: dict[str, str] = {}
		if send_header and idempotency_key is not None:
			headers["Idempotency-Key"] = idempotency_key
		elif send_header and idempotency_key is None:
			headers["Idempotency-Key"] = ""

		response_box: dict[str, object] = {}
		response_headers: dict[str, str] = {}
		form_payload = {"doctype": doctype, "name": name, "cmd": "platform_core.api.access.create_record_link"}
		request = SimpleNamespace(method="POST", headers=headers)
		trial_area = self

		class TargetDoc:
			def __init__(self, doc_type: str, doc_name: str, creation: datetime) -> None:
				self.doctype = doc_type
				self.name = doc_name
				self.creation = creation

			def has_permission(self, permission_type: str, user: str | None = None) -> bool:
				return (
					permission_type in {"read", "share"}
					and user == trial_area.member
					and self.name in trial_area.shareable_records
				)

		def get_meta(_doctype: str):
			return SimpleNamespace(istable=False, issingle=False, is_virtual=False)

		def get_doc(*args, **kwargs):
			if args and isinstance(args[0], str):
				target_type, target_name = args[0], args[1]
				stored = trial_area.records.get(target_name)
				if target_type != "CC179 Note" or stored is None:
					raise record_links.frappe.DoesNotExistError(target_name)
				return TargetDoc(target_type, target_name, stored["creation"])
			row_fields = dict(args[0]) if args and isinstance(args[0], dict) else dict(kwargs)
			return _InsertableRow(trial_area.inserted, row_fields)

		def throw(message: str, exc=None):
			error_type = exc or record_links.frappe.ValidationError
			raise error_type(message)

		fake_frappe = SimpleNamespace(
			local=SimpleNamespace(
				site=self.company_site,
				request=request,
				form_dict=form_payload,
				response=response_box,
				response_headers=response_headers,
			),
			response=response_box,
			flags=SimpleNamespace(mute_messages=False),
			session=SimpleNamespace(user=self.member),
			form_dict=form_payload,
			get_meta=get_meta,
			get_doc=get_doc,
			throw=throw,
			_=lambda text, context=None: text,
			DoesNotExistError=record_links.frappe.DoesNotExistError,
			DuplicateEntryError=record_links.frappe.DuplicateEntryError,
			PermissionError=record_links.frappe.PermissionError,
			ValidationError=record_links.frappe.ValidationError,
		)

		with (
			patch.object(record_links, "frappe", fake_frappe),
			patch.object(record_links, "verify_current_request", lambda **_kw: None),
			patch.object(record_links, "now_datetime", self.clock.now),
			patch.object(record_links, "write_idempotency_service", return_value=self.service),
			patch.object(write_guard, "frappe", fake_frappe),
		):
			reply = unwrap(access_api.create_record_link)(doctype=doctype, name=name)

		self.last_status_code = int(response_box.get("http_status_code", 200))
		self.last_headers = dict(response_headers)
		return reply


class ModuleWriteTrialArea:
	"""Isolated cc-179 trial area driving `platform_core.api.app_modules.call` and `call_action`."""

	MODULE = "notlar"
	ACTION_PATH = "notlar.api.save_entry"

	def __init__(
		self,
		*,
		company_site: str,
		member: str,
		service: write_guard.WriteIdempotencyService | None = None,
	) -> None:
		self.company_site = company_site
		self.member = member
		self.clock = FixedTrialClock()
		self.store = write_guard.InMemoryWriteIdempotencyStore()
		self.service = service or write_guard.WriteIdempotencyService(
			store=self.store, clock=self.clock
		)
		self.objects: dict[str, dict[str, object]] = {}
		self.executions = 0
		self.permitted = True
		self.fail_next = False
		self.last_headers: dict[str, str] = {}

		area = self

		def save_entry(entry_code: str = "", title: str = "") -> dict[str, object]:
			area.executions += 1
			if area.fail_next:
				area.fail_next = False
				raise RuntimeError("Simulated write failure before completion.")
			created_code = entry_code or f"ENTRY-{area.executions:04d}"
			record = {
				"code": created_code,
				"title": title,
				"sequence": area.executions,
			}
			area.objects[created_code] = dict(record)
			return dict(record)

		save_entry.__module__ = "notlar.api"
		self._action_fn = save_entry

	def call_module_write(
		self,
		*,
		action: str = "save_entry",
		params: dict[str, object] | str | None = None,
		idempotency_key: str | None = None,
		send_header: bool = True,
	):
		headers: dict[str, str] = {}
		if send_header:
			headers["Idempotency-Key"] = "" if idempotency_key is None else idempotency_key
		request = SimpleNamespace(method="POST", headers=headers)
		response_box: dict[str, object] = {}
		response_headers: dict[str, str] = {}
		form_payload = {
			"cmd": "platform_core.api.app_modules.call",
			"module": self.MODULE,
			"action": action,
			"params": params,
		}

		def hooks_lookup(hook_name: str, app_name: str | None = None):
			if hook_name == "app_module_actions" and app_name == self.MODULE:
				return {"save_entry": [self.ACTION_PATH], "archive_entry": [self.ACTION_PATH]}
			return {}

		def throw(message: str, exc=None):
			error_type = exc or app_modules_api.frappe.ValidationError
			raise error_type(message)

		fake_frappe = SimpleNamespace(
			local=SimpleNamespace(
				site=self.company_site,
				request=request,
				form_dict=form_payload,
				response=response_box,
				response_headers=response_headers,
				conf={},
				flags=SimpleNamespace(mute_messages=True),
				session=SimpleNamespace(user=self.member),
			),
			response=response_box,
			conf={},
			session=SimpleNamespace(user=self.member),
			form_dict=form_payload,
			whitelisted=[self._action_fn],
			allowed_http_methods_for_whitelisted_func={self._action_fn: ["POST"]},
			get_installed_apps=lambda **_kw: ["frappe", "platform_core", self.MODULE],
			get_hooks=hooks_lookup,
			get_attr=lambda dotted: self._action_fn if dotted == self.ACTION_PATH else None,
			get_site_config=lambda **_kw: {},
			is_whitelisted=lambda fn: None
			if fn is self._action_fn and self.permitted
			else throw("Not permitted", app_modules_api.frappe.PermissionError),
			get_newargs=lambda fn, kwargs: {
				param: val
				for param, val in kwargs.items()
				if param in fn.__code__.co_varnames[: fn.__code__.co_argcount]
			},
			parse_json=lambda raw: __import__("json").loads(raw),
			throw=throw,
			_=lambda text, context=None: text,
			PermissionError=app_modules_api.frappe.PermissionError,
			ValidationError=app_modules_api.frappe.ValidationError,
		)

		with ExitStack() as stack:
			stack.enter_context(patch.object(app_modules_api, "require_session", return_value=self.member))
			stack.enter_context(patch.object(app_modules_api, "frappe", fake_frappe))
			stack.enter_context(
				patch.object(app_modules_api, "write_idempotency_service", return_value=self.service)
			)
			stack.enter_context(patch.object(shell_app_modules, "frappe", fake_frappe))
			stack.enter_context(patch.object(shell_app_modules, "is_system_user", return_value=True))
			stack.enter_context(patch.object(shell_app_modules, "is_valid_http_method", return_value=True))
			stack.enter_context(patch.object(write_guard, "frappe", fake_frappe))
			outcome = unwrap(app_modules_api.call)(module=self.MODULE, action=action, params=params)

		self.last_headers = dict(response_headers)
		return outcome
