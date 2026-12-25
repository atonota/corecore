# SPDX-License-Identifier: MIT
"""CC-179: separate duplicate write requests by company, operation and key.

Expected behaviour comes from task CC-179:

- Request keys are combined with the company site and the operation name.
- Only the first successful response is stored for replay.
- CC-179-A ("two identical additions"): running the same write twice with one key creates one
  object and returns the same response.
- CC-179-B ("same key with different body"): sending a different body under an existing key is
  refused with HTTP 422 `IdempotencyKeyReusedError` and leaves the existing object unchanged.

Each case runs in its own isolated cc-179 trial area with its own company site, user, records and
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


class TestCC179AccessRecordLinkWrites(unittest.TestCase):
	"""CC-179-A and CC-179-B through `platform_core.api.access.create_record_link`."""

	def test_cc_179_a_two_identical_additions_create_one_object_and_same_response(self) -> None:
		trial_a = RecordLinkTrialArea(
			company_site="cc-179-a.example.test",
			member="sharer-a@cc-179.example.test",
			records={"REC-A-0001": {"creation": datetime(2026, 12, 25, 8, 0, 0)}},
		)
		request_key = str(uuid.uuid4())

		first_reply = trial_a.create_link(
			doctype="CC179 Note", name="REC-A-0001", idempotency_key=request_key
		)
		self.assertEqual(trial_a.last_status_code, 200)
		self.assertNotIn("Idempotent-Replayed", trial_a.last_headers)

		second_reply = trial_a.create_link(
			doctype="CC179 Note", name="REC-A-0001", idempotency_key=request_key
		)

		self.assertEqual(len(trial_a.link_rows()), 1)
		self.assertEqual(len(trial_a.audit_rows()), 1)
		self.assertEqual(first_reply, second_reply)
		self.assertEqual(trial_a.last_status_code, 200)
		self.assertEqual(trial_a.last_headers.get("Idempotent-Replayed"), "true")

	def test_cc_179_b_same_key_with_different_body_keeps_existing_object_unchanged(self) -> None:
		trial_b = RecordLinkTrialArea(
			company_site="cc-179-b.example.test",
			member="sharer-b@cc-179.example.test",
			records={
				"REC-B-0001": {"creation": datetime(2026, 12, 25, 8, 10, 0)},
				"REC-B-0002": {"creation": datetime(2026, 12, 25, 8, 20, 0)},
			},
		)
		request_key = str(uuid.uuid4())

		first_reply = trial_b.create_link(
			doctype="CC179 Note", name="REC-B-0001", idempotency_key=request_key
		)
		original_snapshot = dict(trial_b.link_rows()[0])

		with self.assertRaises(idempotency_core.IdempotencyKeyReusedError) as caught:
			trial_b.create_link(
				doctype="CC179 Note", name="REC-B-0002", idempotency_key=request_key
			)

		self.assertEqual(caught.exception.http_status_code, 422)
		self.assertEqual(len(trial_b.link_rows()), 1)
		self.assertEqual(trial_b.link_rows()[0], original_snapshot)
		self.assertEqual(trial_b.link_rows()[0]["name"], first_reply["id"])
		self.assertEqual(trial_b.link_rows()[0]["target_name"], "REC-B-0001")
		self.assertEqual(len(trial_b.audit_rows()), 1)


class TestCC179ModuleWriteActions(unittest.TestCase):
	"""CC-179-A and CC-179-B through `platform_core.api.app_modules.call`."""

	def test_cc_179_a_two_identical_module_additions_create_one_object_and_same_response(self) -> None:
		trial_a = ModuleWriteTrialArea(
			company_site="cc-179-mod-a.example.test",
			member="writer-a@cc-179.example.test",
		)
		request_key = str(uuid.uuid4())

		first_reply = trial_a.call_module_write(
			params={"title": "First shipment note"}, idempotency_key=request_key
		)
		second_reply = trial_a.call_module_write(
			params='{"title": "First shipment note"}', idempotency_key=request_key
		)

		self.assertEqual(trial_a.executions, 1)
		self.assertEqual(len(trial_a.objects), 1)
		self.assertEqual(first_reply, second_reply)
		self.assertEqual(first_reply, {"code": "ENTRY-0001", "title": "First shipment note", "sequence": 1})
		self.assertEqual(trial_a.last_headers.get("Idempotent-Replayed"), "true")

	def test_cc_179_b_same_key_with_different_module_body_keeps_old_object_unchanged(self) -> None:
		trial_b = ModuleWriteTrialArea(
			company_site="cc-179-mod-b.example.test",
			member="writer-b@cc-179.example.test",
		)
		request_key = str(uuid.uuid4())

		created = trial_b.call_module_write(
			params={"entry_code": "NOTE-B-1", "title": "Approved text"},
			idempotency_key=request_key,
		)

		with self.assertRaises(idempotency_core.IdempotencyKeyReusedError) as caught:
			trial_b.call_module_write(
				params={"entry_code": "NOTE-B-1", "title": "Tampered replacement"},
				idempotency_key=request_key,
			)

		self.assertEqual(caught.exception.http_status_code, 422)
		self.assertEqual(trial_b.executions, 1)
		self.assertEqual(list(trial_b.objects.values()), [created])
		self.assertEqual(trial_b.objects["NOTE-B-1"]["title"], "Approved text")


class TestCC179ScopeAndServiceRules(unittest.TestCase):
	"""Verify constructor injection, company+operation scoping, failure recovery and replay checks."""

	def test_service_requires_collaborators_in_constructor(self) -> None:
		clock = FixedTrialClock()
		store = write_guard.InMemoryWriteIdempotencyStore()
		with self.assertRaises(TypeError):
			write_guard.WriteIdempotencyService(None, clock)  # type: ignore[arg-type]
		with self.assertRaises(TypeError):
			write_guard.WriteIdempotencyService(store, None)  # type: ignore[arg-type]

	def test_same_key_across_different_companies_or_operations_stays_isolated(self) -> None:
		shared_store = write_guard.InMemoryWriteIdempotencyStore()
		shared_clock = FixedTrialClock()
		shared_service = write_guard.WriteIdempotencyService(store=shared_store, clock=shared_clock)
		shared_key = str(uuid.uuid4())

		company_one = ModuleWriteTrialArea(
			company_site="cc-179-company-one.example.test",
			member="member@cc-179.example.test",
			service=shared_service,
		)
		company_two = ModuleWriteTrialArea(
			company_site="cc-179-company-two.example.test",
			member="member@cc-179.example.test",
			service=shared_service,
		)

		first_company_reply = company_one.call_module_write(
			action="save_entry",
			params={"entry_code": "C1-01", "title": "Company one record"},
			idempotency_key=shared_key,
		)
		second_company_reply = company_two.call_module_write(
			action="save_entry",
			params={"entry_code": "C2-01", "title": "Company two record"},
			idempotency_key=shared_key,
		)
		other_operation_reply = company_one.call_module_write(
			action="archive_entry",
			params={"entry_code": "C1-02", "title": "Different operation"},
			idempotency_key=shared_key,
		)

		self.assertEqual(first_company_reply["code"], "C1-01")
		self.assertEqual(second_company_reply["code"], "C2-01")
		self.assertEqual(other_operation_reply["code"], "C1-02")
		self.assertEqual(company_one.executions, 2)
		self.assertEqual(company_two.executions, 1)

	def test_failed_attempt_is_not_stored_and_retry_stores_first_successful_response(self) -> None:
		trial = ModuleWriteTrialArea(
			company_site="cc-179-retry.example.test",
			member="writer@cc-179.example.test",
		)
		request_key = str(uuid.uuid4())
		trial.fail_next = True

		with self.assertRaises(RuntimeError):
			trial.call_module_write(params={"title": "Retryable note"}, idempotency_key=request_key)
		self.assertEqual(trial.objects, {})

		first_success = trial.call_module_write(
			params={"title": "Retryable note"}, idempotency_key=request_key
		)
		replayed_success = trial.call_module_write(
			params={"title": "Retryable note"}, idempotency_key=request_key
		)

		self.assertEqual(len(trial.objects), 1)
		self.assertEqual(first_success, replayed_success)
		self.assertEqual(trial.last_headers.get("Idempotent-Replayed"), "true")

	def test_unsuccessful_status_code_is_not_stored_as_first_successful_response(self) -> None:
		trial = RecordLinkTrialArea(
			company_site="cc-179-status.example.test",
			member="sharer@cc-179.example.test",
			records={"REC-S-1": {"creation": datetime(2026, 12, 25, 8, 30, 0)}},
		)
		request_key = str(uuid.uuid4())
		trial.shareable_records.clear()

		denied_reply = trial.create_link(
			doctype="CC179 Note", name="REC-S-1", idempotency_key=request_key
		)
		self.assertEqual(trial.last_status_code, 404)
		self.assertEqual(denied_reply, {"status": "unavailable"})

		trial.shareable_records.add("REC-S-1")
		created_reply = trial.create_link(
			doctype="CC179 Note", name="REC-S-1", idempotency_key=request_key
		)
		replayed_reply = trial.create_link(
			doctype="CC179 Note", name="REC-S-1", idempotency_key=request_key
		)

		self.assertEqual(trial.last_status_code, 200)
		self.assertIn("id", created_reply)
		self.assertEqual(created_reply, replayed_reply)
		self.assertEqual(len(trial.link_rows()), 1)

	def test_malformed_key_header_is_rejected_without_running_operation(self) -> None:
		trial = ModuleWriteTrialArea(
			company_site="cc-179-key.example.test",
			member="writer@cc-179.example.test",
		)
		for bad_key in (None, "not-a-uuid", str(uuid.uuid4()).upper()):
			with self.subTest(bad_key=bad_key):
				with self.assertRaises(idempotency_core.IdempotencyKeyMissingError) as caught:
					trial.call_module_write(
						params={"title": "Rejected write"}, idempotency_key=bad_key
					)
				self.assertEqual(caught.exception.http_status_code, 400)
		self.assertEqual(trial.executions, 0)
		self.assertEqual(trial.objects, {})

	def test_replay_rechecks_caller_permission(self) -> None:
		trial = ModuleWriteTrialArea(
			company_site="cc-179-perm.example.test",
			member="writer@cc-179.example.test",
		)
		request_key = str(uuid.uuid4())
		trial.call_module_write(params={"title": "Permitted first"}, idempotency_key=request_key)

		trial.permitted = False
		with self.assertRaises(app_modules_api.frappe.PermissionError):
			trial.call_module_write(params={"title": "Permitted first"}, idempotency_key=request_key)

	def test_requests_without_idempotency_header_execute_each_time(self) -> None:
		trial = ModuleWriteTrialArea(
			company_site="cc-179-unkeyed.example.test",
			member="writer@cc-179.example.test",
		)
		first_reply = trial.call_module_write(params={"title": "Note one"}, send_header=False)
		second_reply = trial.call_module_write(params={"title": "Note one"}, send_header=False)

		self.assertEqual(trial.executions, 2)
		self.assertNotEqual(first_reply["code"], second_reply["code"])

	def test_call_action_sdk_entry_separates_duplicate_writes_and_rejects_different_body(self) -> None:
		from platform_core.sdk import Extension, Module, Registry

		created_entries: dict[str, dict[str, object]] = {}
		clock = FixedTrialClock()
		service = write_guard.WriteIdempotencyService(
			store=write_guard.InMemoryWriteIdempotencyStore(),
			clock=clock,
		)

		class SampleNotesModule(Module):
			actions = ("add_note",)

			def permitted(self, action: str) -> bool:
				return action == "add_note"

			def add_note(self) -> dict[str, object]:
				note_code = str(app_modules_api.frappe.local.form_dict.get("note_code") or "SDK-1")
				note_title = str(app_modules_api.frappe.local.form_dict.get("title") or "")
				created = {"code": note_code, "title": note_title, "count": len(created_entries) + 1}
				created_entries[note_code] = dict(created)
				return dict(created)

		registry = Registry(
			installed={"notlar"},
			enabled={"notlar"},
			loader=lambda _dotted: SampleNotesModule,
		)
		registry.register(
			Extension(
				app="notlar",
				name="notes",
				actions=("add_note",),
				version="1.0.0",
				module_class="notlar.notes.SampleNotesModule",
			)
		)

		def invoke_sdk_action(key: str, note_code: str, title: str):
			response_headers: dict[str, str] = {}
			form_payload = {
				"cmd": "platform_core.api.app_modules.call_action",
				"module": "notlar.notes",
				"action": "add_note",
				"note_code": note_code,
				"title": title,
			}

			def raise_throw(message: str, exc=None):
				error_type = exc or app_modules_api.frappe.ValidationError
				raise error_type(message)

			fake_frappe = SimpleNamespace(
				local=SimpleNamespace(
					site="cc-179-sdk.example.test",
					request=SimpleNamespace(method="POST", headers={"Idempotency-Key": key}),
					form_dict=form_payload,
					response={},
					response_headers=response_headers,
				),
				response={},
				conf={},
				session=SimpleNamespace(user="sdk-writer@cc-179.example.test"),
				form_dict=form_payload,
				throw=raise_throw,
				_=lambda text, context=None: text,
				PermissionError=app_modules_api.frappe.PermissionError,
				ValidationError=app_modules_api.frappe.ValidationError,
			)
			with (
				patch.object(app_modules_api, "require_session", return_value="sdk-writer@cc-179.example.test"),
				patch.object(app_modules_api, "closed_modules", return_value=set()),
				patch.object(app_modules_api.Registry, "current", return_value=registry),
				patch.object(app_modules_api, "write_idempotency_service", return_value=service),
				patch.object(app_modules_api, "frappe", fake_frappe),
				patch.object(write_guard, "frappe", fake_frappe),
			):
				reply = unwrap(app_modules_api.call_action)(module="notlar.notes", action="add_note")
			return reply, response_headers

		request_key = str(uuid.uuid4())
		first_reply, first_headers = invoke_sdk_action(request_key, "SDK-01", "Original SDK note")
		second_reply, second_headers = invoke_sdk_action(request_key, "SDK-01", "Original SDK note")

		self.assertEqual(first_reply, second_reply)
		self.assertNotIn("Idempotent-Replayed", first_headers)
		self.assertEqual(second_headers.get("Idempotent-Replayed"), "true")
		self.assertEqual(len(created_entries), 1)

		with self.assertRaises(idempotency_core.IdempotencyKeyReusedError) as caught:
			invoke_sdk_action(request_key, "SDK-01", "Modified SDK note")
		self.assertEqual(caught.exception.http_status_code, 422)
		self.assertEqual(created_entries["SDK-01"]["title"], "Original SDK note")

	def test_in_progress_and_expired_locks_follow_contract_rules(self) -> None:
		clock = FixedTrialClock()
		store = write_guard.InMemoryWriteIdempotencyStore()
		service = write_guard.WriteIdempotencyService(store=store, clock=clock, lock_seconds=120)
		request_key = str(uuid.uuid4())
		scope = write_guard.WriteScope(
			organization="cc-179-lock.example.test",
			operation="notlar.save_entry",
			key=request_key,
			account="writer@cc-179.example.test",
		)
		payload = {"title": "Locked write"}
		store.reserve(scope, idempotency_core.digest(payload), clock.now() + timedelta(seconds=120))

		response_headers: dict[str, str] = {}

		def raise_throw(message: str, exc=None):
			error_type = exc or idempotency_core.IdempotencyInProgressError
			raise error_type(message)

		fake_frappe = SimpleNamespace(
			local=SimpleNamespace(response={}, response_headers=response_headers),
			response={},
			throw=raise_throw,
			_=lambda text, context=None: text,
			PermissionError=PermissionError,
		)
		with patch.object(write_guard, "frappe", fake_frappe):
			with self.assertRaises(idempotency_core.IdempotencyInProgressError) as busy:
				service.execute(
					organization=scope.organization,
					account=scope.account,
					operation=scope.operation,
					key=request_key,
					payload=payload,
					action=lambda: {"saved": True},
				)
			self.assertEqual(busy.exception.http_status_code, 409)
			self.assertEqual(response_headers.get("Retry-After"), "2")

			# After the lock expires, a retry takes over and stores the first successful response.
			clock.advance(seconds=121)
			taken_over = service.execute(
				organization=scope.organization,
				account=scope.account,
				operation=scope.operation,
				key=request_key,
				payload=payload,
				action=lambda: {"saved": True, "attempt": "recovered"},
			)
			replayed = service.execute(
				organization=scope.organization,
				account=scope.account,
				operation=scope.operation,
				key=request_key,
				payload=payload,
				action=lambda: {"saved": True, "attempt": "unexpected"},
			)

		self.assertEqual(taken_over, {"saved": True, "attempt": "recovered"})
		self.assertEqual(replayed, taken_over)
		self.assertEqual(response_headers.get("Idempotent-Replayed"), "true")

	def test_site_store_persists_row_and_first_response_with_injected_collaborators(self) -> None:
		rows: dict[str, dict[str, object]] = {}
		cache_entries: dict[str, tuple[str, int]] = {}
		clock = FixedTrialClock()

		class FakeCache:
			def set_value(self, cache_key: str, payload_text: str, expires_in_sec: int = 0) -> None:
				cache_entries[cache_key] = (payload_text, expires_in_sec)

			def get_value(self, cache_key: str) -> str | None:
				stored_pair = cache_entries.get(cache_key)
				return stored_pair[0] if stored_pair is not None else None

			def delete_value(self, cache_key: str) -> None:
				cache_entries.pop(cache_key, None)

		class FakeInsertBuilder:
			def __init__(self) -> None:
				self._columns: tuple[str, ...] = ()
				self._values: tuple[object, ...] = ()

			def columns(self, *names: str):
				self._columns = names
				return self

			def insert(self, *column_values: object):
				self._values = column_values
				return self

			def run(self) -> None:
				mapped = dict(zip(self._columns, self._values, strict=True))
				row_id = str(mapped["name"])
				if row_id in rows:
					raise _StandInDuplicateEntryError(row_id)
				rows[row_id] = mapped

		class FakeDatabase:
			def __init__(self) -> None:
				self.commits = 0
				self.rollbacks = 0

			def is_duplicate_entry(self, error: Exception) -> bool:
				return isinstance(error, _StandInDuplicateEntryError)

			def commit(self) -> None:
				self.commits += 1

			def rollback(self) -> None:
				self.rollbacks += 1

			def get_value(self, _doctype: str, filters, fields, as_dict: bool = False, for_update: bool = False):
				if isinstance(filters, str):
					found = rows.get(filters)
					return found.get(fields) if found is not None else None
				for stored in rows.values():
					if all(stored.get(col) == expected for col, expected in filters.items()):
						if as_dict:
							return SimpleNamespace(**{col: stored.get(col) for col in fields})
						return stored.get(fields)
				return None

			def set_value(self, _doctype: str, row_id: str, updates: dict, update_modified: bool = False) -> None:
				rows[row_id].update(updates)

			def delete(self, _doctype: str, filters: dict) -> None:
				row_id = str(filters["name"])
				if row_id in rows and rows[row_id].get("attempt_id") == filters.get("attempt_id"):
					del rows[row_id]

		fake_db = FakeDatabase()
		fake_cache = FakeCache()
		site_store = write_guard.SiteWriteIdempotencyStore(
			database=fake_db,
			cache_provider=lambda: fake_cache,
		)
		service = write_guard.WriteIdempotencyService(store=site_store, clock=clock)
		request_key = str(uuid.uuid4())
		response_headers: dict[str, str] = {}

		def raise_throw(message: str, exc=None):
			error_type = exc or _StandInValidationError
			raise error_type(message)

		fake_frappe = SimpleNamespace(
			local=SimpleNamespace(response={}, response_headers=response_headers),
			response={},
			qb=SimpleNamespace(DocType=lambda name: name, into=lambda _table: FakeInsertBuilder()),
			QueryTimeoutError=_StandInQueryTimeoutError,
			QueryDeadlockError=_StandInQueryDeadlockError,
			PermissionError=_StandInPermissionError,
			throw=raise_throw,
			_=lambda text, context=None: text,
		)

		calls = 0

		def perform_write() -> dict[str, object]:
			nonlocal calls
			calls += 1
			return {"created": "OBJ-01", "calls": calls}

		with (
			patch.object(write_guard, "frappe", fake_frappe),
			patch.object(write_guard, "now_datetime", clock.now),
		):
			first_reply = service.execute(
				organization="cc-179-site-store.example.test",
				account="writer@cc-179.example.test",
				operation="notlar.create",
				key=request_key,
				payload={"title": "Stored in site cache"},
				action=perform_write,
			)
			second_reply = service.execute(
				organization="cc-179-site-store.example.test",
				account="writer@cc-179.example.test",
				operation="notlar.create",
				key=request_key,
				payload={"title": "Stored in site cache"},
				action=perform_write,
			)

		self.assertEqual(calls, 1)
		self.assertEqual(first_reply, {"created": "OBJ-01", "calls": 1})
		self.assertEqual(second_reply, first_reply)
		self.assertEqual(len(rows), 1)
		self.assertEqual(len(cache_entries), 1)
		self.assertEqual(response_headers.get("Idempotent-Replayed"), "true")


if __name__ == "__main__":
	unittest.main()
