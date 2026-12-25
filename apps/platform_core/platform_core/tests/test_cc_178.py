# SPDX-License-Identifier: MIT
"""CC-178: unify error responses with field mapping and hidden internal traces.

Expected behaviour comes from task CC-178:

- CC-178-A: an operation runs with an invalid date field in its own "cc-178" trial sandbox.
  The response maps the error code to the field and returns the field name and a correction
  message without internal framework diagnostics.
- CC-178-B: an unexpected server failure runs in a separate "cc-178" trial sandbox.
  Technical traces, file paths, queries and internal exception classes never reach the user
  response.

Both cases exercise the real product entry points (`platform_core.api.collection.save_record`,
`platform_core.api.app_modules.call` and the `after_request` hook
`platform_core.shell.headers.add_security_headers`) while keeping their data, users, schemas
and injected services completely separate.
"""

import importlib
import importlib.util
import json
import sys
import types
import unittest
from datetime import datetime, timedelta
from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
REAL_WERKZEUG = "werkzeug" in sys.modules or importlib.util.find_spec("werkzeug") is not None

TURKISH_CATALOG = {
	("Enter a valid date in YYYY-MM-DD format.", "platform_core.shell"): (
		"YYYY-AA-GG biçiminde geçerli bir tarih girin."
	),
	("Correct the highlighted fields and try again.", "platform_core.shell"): (
		"İşaretlenen alanları düzeltip yeniden deneyin."
	),
	("The server could not complete the request.", "platform_core.shell"): (
		"Sunucu isteği tamamlayamadı."
	),
}


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class _StandInResponse:
	"""Minimal HTTP response stand-in used only when Werkzeug is not installed."""

	def __init__(
		self,
		body: str | bytes = b"",
		status: int = 200,
		mimetype: str = "text/plain",
		headers: dict[str, str] | None = None,
	) -> None:
		self.status_code = status
		self.mimetype = mimetype
		self.is_streamed = False
		self.headers = dict(headers or {})
		self._raw = body.encode("utf-8") if isinstance(body, str) else bytes(body)
		self.headers["Content-Length"] = str(len(self._raw))

	def get_data(self, as_text: bool = False) -> str | bytes:
		return self._raw.decode("utf-8") if as_text else self._raw

	def set_data(self, content: str | bytes) -> None:
		self._raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
		self.headers["Content-Length"] = str(len(self._raw))


class _StandInRequest:
	def __init__(self, path: str = "/") -> None:
		self.path = path


def _stand_ins() -> dict[str, types.ModuleType]:
	def decorator(*_args, **_kwargs):
		return lambda function: function

	class ValidationError(Exception):
		http_status_code = 417

	class TimestampMismatchError(ValidationError):
		pass

	frappe = _module(
		"frappe",
		# CC-167 meters module actions from site config. This trial meters none.
		conf={},
		whitelist=decorator,
		has_permission=lambda kind, action, doc=None, user=None: (
			kind == "User" and action == "read" and doc == user
		),
		_=lambda text, context=None: text,
		PermissionError=PermissionError,
		ValidationError=ValidationError,
		DoesNotExistError=LookupError,
		TimestampMismatchError=TimestampMismatchError,
		local=SimpleNamespace(response={}, response_headers={}, session=SimpleNamespace(user="Guest")),
		log_error=lambda *args, **kwargs: None,
		clear_messages=lambda: None,
		parse_json=json.loads,
		only_for=lambda *_args, **_kwargs: None,
		is_whitelisted=lambda _fn: None,
		get_newargs=lambda _fn, kwargs: dict(kwargs),
	)
	frappe.__path__ = []
	frappe_utils = _module("frappe.utils", sbool=bool)
	frappe_utils.__path__ = []
	api_package = _module("platform_core.api")
	api_package.__path__ = [str(PACKAGE / "api")]
	modules = {
		"frappe": frappe,
		"platform_core.api": api_package,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"frappe.utils": frappe_utils,
		"frappe.custom.doctype.custom_field.custom_field": _module(
			"frappe.custom.doctype.custom_field.custom_field", create_custom_field=None
		),
		"frappe.handler": _module("frappe.handler", is_valid_http_method=lambda _fn: True),
		"frappe.installer": _module("frappe.installer", update_site_config=lambda *_a, **_k: None),
		"frappe.permissions": _module("frappe.permissions", is_system_user=lambda: True),
		"frappe.utils.synchronization": _module("frappe.utils.synchronization", filelock=None),
		"frappe.model": _module(
			"frappe.model",
			NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break", "HTML", "Button"),
			get_permitted_fields=None,
		),
		"requests": _module("requests", post=None, RequestException=OSError),
		"platform_core.ai.registry": _module("platform_core.ai.registry", app_tool_references=lambda: {}),
		# CC-179 adds an Idempotency-Key path. Without the header the call takes the plain path.
		"platform_core.idempotency.write_guard": _module(
			"platform_core.idempotency.write_guard",
			WriteIdempotencyService=object,
			has_idempotency_header=lambda: False,
			merged_request_payload=None,
			read_idempotency_header=None,
			site_write_idempotency_service=None,
		),
		"platform_core.shell.bootstrap": _module("platform_core.shell.bootstrap", get_bootstrap=None),
		"platform_core.shell.cache": _module(
			"platform_core.shell.cache", BOOTSTRAP_KEY_PREFIX="bootstrap:", forget_user_bootstrap=None
		),
		"platform_core.shell.core_compatibility": _module(
			"platform_core.shell.core_compatibility", CoreCompatibility=object, core_compatibility=None
		),
		"platform_core.shell.native_metadata": _module(
			"platform_core.shell.native_metadata", website_method_allowed=lambda _fn: True
		),
		"platform_core.shell.http": _module("platform_core.shell.http", no_store=None, require_session=None),
		"platform_core.shell.collection": _module(
			"platform_core.shell.collection",
			read_list=None,
			read_list_query=None,
			read_query=None,
			read_summary=None,
		),
		"platform_core.shell.list_export": _module(
			"platform_core.shell.list_export", export_list=None, read_query=None
		),
	}
	if not REAL_WERKZEUG:
		modules["werkzeug"] = _module("werkzeug")
		modules["werkzeug.wrappers"] = _module(
			"werkzeug.wrappers", Request=_StandInRequest, Response=_StandInResponse
		)
	return modules


def _load_product():
	names = (
		"platform_core.shell.error_response",
		"platform_core.shell.headers",
		"platform_core.shell.api",
		"platform_core.shell.record_edit",
		"platform_core.version_check",
		"platform_core.api.collection",
		"platform_core.shell.app_modules",
		"platform_core.api.app_modules",
	)
	if REAL_FRAPPE:
		loaded = [importlib.import_module(name) for name in names]
		from werkzeug.wrappers import Request, Response

		return (*loaded, Request, Response)
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		loaded = [importlib.import_module(name) for name in names]
		wrappers = sys.modules["werkzeug.wrappers"]
		return (*loaded, wrappers.Request, wrappers.Response)


(
	error_response,
	headers_module,
	shell_api,
	record_edit,
	version_check,
	collection_api,
	app_modules,
	app_modules_api,
	HttpRequest,
	HttpResponse,
) = _load_product()


class CatalogTranslator:
	"""Constructor-injected translator double supporting English and Turkish catalogs."""

	def __init__(self, language: str = "en") -> None:
		self.language = language
		self.calls: list[tuple[str, str | None]] = []

	def translate(self, message: str, *, context: str | None = None) -> str:
		self.calls.append((message, context))
		if self.language == "tr":
			return TURKISH_CATALOG.get((message, context), message)
		return message


class RecordingErrorReporter:
	"""Constructor-injected error reporter double that records safe operational metadata."""

	def __init__(self) -> None:
		self.entries: list[tuple[str, dict[str, object]]] = []

	def report(self, operation: str, details: dict[str, object]) -> None:
		self.entries.append((operation, dict(details)))


class TrialField(SimpleNamespace):
	def get(self, key: str, default=None):
		return getattr(self, key, default)


class TrialMeta:
	"""Schema definition for one isolated cc-178 trial sandbox."""

	def __init__(self, doctype: str, fields: list[dict[str, object]]) -> None:
		self.name = doctype
		self.istable = 0
		self.fields = [TrialField(permlevel=0, read_only=0, **field_spec) for field_spec in fields]

	def get_field(self, fieldname: str):
		return next((candidate for candidate in self.fields if candidate.fieldname == fieldname), None)

	def get_masked_fields(self, parenttype=None):
		return []


class TrialRecordStore:
	"""Isolated single-record table for one cc-178 trial sandbox."""

	def __init__(
		self,
		doctype: str,
		record_name: str,
		initial_values: dict[str, object],
		*,
		save_failure: Exception | None = None,
	) -> None:
		self.doctype = doctype
		self.record_name = record_name
		self.values = dict(initial_values)
		self.modified = datetime(2026, 12, 25, 8, 30, 0, 100000)
		self.saves = 0
		self.save_failure = save_failure

	def version(self) -> str:
		return str(self.modified)


class TrialDocument:
	def __init__(self, store: TrialRecordStore) -> None:
		self._store = store
		self.doctype = store.doctype
		self.name = store.record_name
		self.modified = store.modified
		self.__dict__.update(store.values)

	def check_permission(self, permission_type: str) -> None:
		if permission_type != "write":
			raise PermissionError(permission_type)

	def update(self, changed: dict[str, object]) -> None:
		self.__dict__.update(changed)

	def save(self) -> None:
		if self._store.save_failure is not None:
			raise self._store.save_failure
		self._store.values.update({key: getattr(self, key) for key in self._store.values})
		self._store.modified = self._store.modified + timedelta(seconds=5)
		self._store.saves += 1
		self.modified = self._store.modified


class IsolatedCC178Sandbox:
	"""Dedicated cc-178 trial environment. Two instances share no user, schema, row or service."""

	def __init__(
		self,
		*,
		user: str,
		meta: TrialMeta,
		store: TrialRecordStore,
		language: str = "en",
	) -> None:
		self.user = user
		self.meta = meta
		self.store = store
		self.translator = CatalogTranslator(language=language)
		self.reporter = RecordingErrorReporter()
		self.service = shell_api.ErrorResponseService(self.translator, self.reporter)
		self.response_payload: dict[str, object] = {}
		self.response_headers: dict[str, str] = {}
		self.cleared_messages = 0

	def _clear_messages(self) -> None:
		self.cleared_messages += 1

	def save_via_endpoint(self, values: dict[str, object]) -> tuple[int, dict[str, object], Exception | None]:
		"""Call `platform_core.api.collection.save_record` and run the `after_request` HTTP hook."""
		self.response_payload = {}
		self.response_headers = {}
		writable_names = [field.fieldname for field in self.meta.fields if not field.read_only]

		def throw(message: str, exception=None):
			error_class = exception or Exception
			raise error_class(message)

		def get_doc(doctype: str, name: str, for_update: bool = False):
			if (doctype, name, for_update) != (self.meta.name, self.store.record_name, True):
				raise LookupError(name)
			return TrialDocument(self.store)

		def permitted(doctype: str, parenttype=None, user=None, permission_type=None, ignore_virtual=False):
			if (doctype, user, permission_type) != (self.meta.name, self.user, "write"):
				return []
			return list(writable_names)

		fake_frappe = SimpleNamespace(
			session=SimpleNamespace(user=self.user),
			local=SimpleNamespace(
				response=self.response_payload,
				response_headers=self.response_headers,
				session=SimpleNamespace(user=self.user),
				path=None,
			),
			form_dict={
				"doctype": self.meta.name,
				"name": self.store.record_name,
				"version": self.store.version(),
				"values": values,
			},
			get_meta=lambda _doctype: self.meta,
			get_doc=get_doc,
			has_permission=lambda kind, action, doc=None, user=None: (
				kind == "User" and action == "read" and doc == user
			),
			_=lambda text, context=None: self.translator.translate(text, context=context),
			throw=throw,
			clear_messages=self._clear_messages,
			PermissionError=PermissionError,
			UniqueValidationError=type("UniqueValidationError", (Exception,), {}),
		)
		caught: Exception | None = None
		with (
			patch.object(collection_api, "frappe", fake_frappe),
			patch.object(collection_api, "require_session", return_value=self.user),
			patch.object(record_edit, "frappe", fake_frappe),
			patch.object(record_edit, "get_permitted_fields", permitted),
			patch.object(record_edit, "error_response_service", return_value=self.service),
			patch.object(error_response, "frappe", fake_frappe, create=True),
			patch.object(headers_module, "frappe", fake_frappe),
			patch.object(headers_module, "error_response_service", return_value=self.service),
			patch.object(version_check, "frappe", fake_frappe),
			patch.object(version_check, "_", fake_frappe._),
		):
			try:
				saved = unwrap(collection_api.save_record)()
				http_response = HttpResponse(
					json.dumps({"message": saved}),
					status=200,
					mimetype="application/json",
				)
			except Exception as error:
				caught = error
				status = int(
					self.response_payload.get("http_status_code")
					or getattr(error, "http_status_code", 500)
				)
				raw_error_body = {
					key: entry
					for key, entry in self.response_payload.items()
					if key != "http_status_code"
				}
				# Simulate the internal framework fields Frappe attaches when rendering an exception.
				raw_error_body.update(
					{
						"exc_type": type(error).__name__,
						"exception": f"{type(error).__module__}.{type(error).__name__}: {error}",
						"exc": '["Traceback (most recent call last):\\n  File \\"/srv/bench/apps/platform_core/record_edit.py\\", line 98, in save_record\\n    raise error"]',
						"_exc_source": "platform_core (app)",
						"_debug_messages": '["SQL: SELECT internal_column FROM tabInternal"]',
						"_server_messages": json.dumps([json.dumps({"message": str(error)})]),
					}
				)
				http_response = HttpResponse(
					json.dumps(raw_error_body),
					status=status,
					mimetype="application/json",
				)
			request = (
				HttpRequest.from_values(path="/api/method/platform_core.api.collection.save_record")
				if hasattr(HttpRequest, "from_values")
				else HttpRequest("/api/method/platform_core.api.collection.save_record")
			)
			headers_module.add_security_headers(http_response, request)
		return http_response.status_code, json.loads(http_response.get_data(as_text=True)), caught


class TestCC178InvalidDateFieldTrial(unittest.TestCase):
	"""CC-178-A runs in its own trial sandbox with its own user, schema, row and services."""

	DOCTYPE = "CC178 Date Trial"
	RECORD = "CC178-DATE-0001"
	USER = "cc178.date.trial@example.test"

	def _new_sandbox(self, language: str = "en") -> IsolatedCC178Sandbox:
		meta = TrialMeta(
			self.DOCTYPE,
			[
				{"fieldname": "title", "fieldtype": "Data", "label": "Title"},
				{"fieldname": "due_date", "fieldtype": "Date", "label": "Due Date"},
				{"fieldname": "start_date", "fieldtype": "Date", "label": "Start Date"},
			],
		)
		store = TrialRecordStore(
			self.DOCTYPE,
			self.RECORD,
			{"title": "CC178 trial A", "due_date": "2026-05-01", "start_date": "2026-04-01"},
		)
		return IsolatedCC178Sandbox(user=self.USER, meta=meta, store=store, language=language)

	def test_cc_178_a_invalid_date_field_returns_field_name_and_correction_message(self):
		sandbox = self._new_sandbox(language="tr")

		for invalid_date in ("2026-02-30", "31.02.2026", "gecersiz-tarih", "2026-05-01T10:00:00"):
			with self.subTest(invalid_date=invalid_date):
				status, body, caught = sandbox.save_via_endpoint({"due_date": invalid_date})

				self.assertEqual(status, 400)
				self.assertIsInstance(caught, shell_api.FieldValidationError)
				self.assertEqual(sandbox.store.saves, 0)
				self.assertEqual(sandbox.store.values["due_date"], "2026-05-01")
				self.assertEqual(body.get("exc_type"), "FieldValidationError")
				self.assertEqual(
					body["error"],
					{
						"code": "invalid_date",
						"field": "due_date",
						"message": "YYYY-AA-GG biçiminde geçerli bir tarih girin.",
						"fields": [
							{
								"field": "due_date",
								"code": "invalid_date",
								"message": "YYYY-AA-GG biçiminde geçerli bir tarih girin.",
							}
						],
					},
				)
				serialized = json.dumps(body, ensure_ascii=False)
				for internal_marker in (
					"Traceback",
					"/srv/bench",
					"_server_messages",
					"_exc_source",
					"_debug_messages",
					"exception",
					invalid_date,
				):
					self.assertNotIn(internal_marker, serialized)
				self.assertNotIn("exc", body)
				self.assertEqual(sandbox.reporter.entries, [])

		# After correcting the date field, the exact same endpoint saves the record cleanly.
		status, saved_body, caught = sandbox.save_via_endpoint({"due_date": "2026-05-15"})
		self.assertEqual(status, 200)
		self.assertIsNone(caught)
		self.assertEqual(sandbox.store.saves, 1)
		self.assertEqual(sandbox.store.values["due_date"], "2026-05-15")
		self.assertEqual(saved_body["message"]["name"], self.RECORD)

	def test_multiple_invalid_date_fields_map_each_field_separately(self):
		sandbox = self._new_sandbox(language="en")

		status, body, caught = sandbox.save_via_endpoint(
			{"title": "Valid title", "start_date": "2026-13-01", "due_date": "2026-02-29"}
		)

		self.assertEqual(status, 400)
		self.assertIsInstance(caught, shell_api.FieldValidationError)
		self.assertEqual(sandbox.store.saves, 0)
		self.assertEqual(
			body["error"],
			{
				"code": "invalid_date",
				"message": "Correct the highlighted fields and try again.",
				"fields": [
					{
						"field": "start_date",
						"code": "invalid_date",
						"message": "Enter a valid date in YYYY-MM-DD format.",
					},
					{
						"field": "due_date",
						"code": "invalid_date",
						"message": "Enter a valid date in YYYY-MM-DD format.",
					},
				],
			},
		)


class TestCC178UnexpectedServerErrorTrial(unittest.TestCase):
	"""CC-178-B runs in a separate trial sandbox so the two examples share no state."""

	DOCTYPE = "CC178 Server Failure Trial"
	RECORD = "CC178-FAIL-0009"
	USER = "cc178.server.trial@example.test"
	INTERNAL_DATABASE_TRACE = (
		"Operational failure on /srv/bench/sites/cc178-trial/site_config.json: "
		"SELECT internal_column FROM tabDiagnostic WHERE host='10.20.30.40'"
	)

	def _new_failure_sandbox(self, language: str = "tr") -> IsolatedCC178Sandbox:
		meta = TrialMeta(
			self.DOCTYPE,
			[
				{"fieldname": "subject", "fieldtype": "Data", "label": "Subject"},
				{"fieldname": "planned_on", "fieldtype": "Date", "label": "Planned On"},
			],
		)
		store = TrialRecordStore(
			self.DOCTYPE,
			self.RECORD,
			{"subject": "CC178 trial B", "planned_on": "2026-06-10"},
			save_failure=RuntimeError(self.INTERNAL_DATABASE_TRACE),
		)
		return IsolatedCC178Sandbox(user=self.USER, meta=meta, store=store, language=language)

	def test_cc_178_b_unexpected_server_error_exposes_no_technical_traces(self):
		sandbox = self._new_failure_sandbox(language="tr")

		status, body, caught = sandbox.save_via_endpoint({"planned_on": "2026-06-12"})

		self.assertEqual(status, 500)
		self.assertIsInstance(caught, shell_api.InternalServerError)
		self.assertIsNone(caught.__cause__)
		self.assertTrue(caught.__suppress_context__)
		self.assertEqual(sandbox.store.saves, 0)
		self.assertEqual(sandbox.store.values["planned_on"], "2026-06-10")
		self.assertEqual(
			body,
			{
				"exc_type": "InternalServerError",
				"error": {
					"code": "internal_error",
					"message": "Sunucu isteği tamamlayamadı.",
				},
			},
		)
		serialized = json.dumps(body, ensure_ascii=False)
		for leaked_detail in (
			"Traceback",
			"RuntimeError",
			"/srv/bench",
			"site_config.json",
			"SELECT",
			"internal_column",
			"10.20.30.40",
			"_server_messages",
			"_exc_source",
			"_debug_messages",
		):
			self.assertNotIn(leaked_detail, serialized)
		self.assertEqual(
			sandbox.reporter.entries,
			[
				(
					"collection.save_record",
					{
						"code": "internal_error",
						"error_type": "RuntimeError",
						"operation": "collection.save_record",
						"status": 500,
					},
				)
			],
		)
		self.assertNotIn("internal_column", json.dumps(sandbox.reporter.entries))

	def test_unhandled_500_on_any_endpoint_strips_traces_in_after_request_hook(self):
		translator = CatalogTranslator(language="en")
		reporter = RecordingErrorReporter()
		service = shell_api.ErrorResponseService(translator, reporter)
		raw_500 = {
			"exc_type": "ZeroDivisionError",
			"exception": "ZeroDivisionError: division by zero in /srv/bench/apps/platform_core/api/access.py",
			"exc": '["Traceback (most recent call last):\\n  File \\"/srv/bench/apps/platform_core/api/access.py\\", line 88"]',
			"_exc_source": "platform_core (app)",
			"_debug_messages": '["internal frame state"]',
			"_server_messages": '["{\\"message\\": \\"division by zero\\"}"]',
			"message": "partial internal value",
		}
		fake_frappe = SimpleNamespace(
			local=SimpleNamespace(
				response_headers={},
				session=SimpleNamespace(user=self.USER),
				path=None,
			),
		)
		http_response = HttpResponse(json.dumps(raw_500), status=500, mimetype="application/json")
		request = (
			HttpRequest.from_values(path="/api/method/platform_core.api.access.list_permission_logs")
			if hasattr(HttpRequest, "from_values")
			else HttpRequest("/api/method/platform_core.api.access.list_permission_logs")
		)
		with (
			patch.object(headers_module, "frappe", fake_frappe),
			patch.object(headers_module, "error_response_service", return_value=service),
		):
			headers_module.add_security_headers(http_response, request)

		cleaned = json.loads(http_response.get_data(as_text=True))
		self.assertEqual(
			cleaned,
			{
				"error": {
					"code": "internal_error",
					"message": "The server could not complete the request.",
				}
			},
		)
		for marker in ("Traceback", "ZeroDivisionError", "/srv/bench", "access.py", "partial internal"):
			self.assertNotIn(marker, http_response.get_data(as_text=True))

	def test_module_dispatcher_wraps_unexpected_crash_without_leaking_trace(self):
		translator = CatalogTranslator(language="en")
		reporter = RecordingErrorReporter()
		service = shell_api.ErrorResponseService(translator, reporter)
		response_box: dict[str, object] = {}
		fake_frappe = SimpleNamespace(
			local=SimpleNamespace(response=response_box),
			clear_messages=lambda: None,
			get_newargs=lambda _fn, kwargs: dict(kwargs),
			get_hooks=lambda _hook, app_name=None: {},
		)

		def crashing_handler(record_id: str):
			raise RuntimeError(f"Crash reading /srv/private/{record_id}.key")

		dispatcher = app_modules.LocalModuleDispatcher(app_modules.MonotonicClock(), service)
		command = SimpleNamespace(module="cc178_notes", action="sync_dates", params={"record_id": "N-1"})
		with (
			patch.object(app_modules, "frappe", fake_frappe),
			patch.object(error_response, "frappe", fake_frappe, create=True),
			self.assertRaises(shell_api.InternalServerError) as failure,
		):
			dispatcher.run(crashing_handler, command)

		self.assertNotIn("/srv/private", str(failure.exception))
		self.assertEqual(
			response_box["error"],
			{
				"code": "internal_error",
				"message": "The server could not complete the request.",
			},
		)
		self.assertEqual(reporter.entries[0][0], "cc178_notes.sync_dates")


class TestCC178ConstructorInjection(unittest.TestCase):
	"""Services must arrive through the constructor; missing collaborators fail immediately."""

	def test_missing_translator_or_reporter_is_rejected(self):
		translator = CatalogTranslator()
		reporter = RecordingErrorReporter()
		for bad_translator in (None, object(), MagicMock(spec=[])):
			with self.subTest(translator=bad_translator), self.assertRaises(
				error_response.MissingDependencyError
			):
				shell_api.ErrorResponseService(bad_translator, reporter)
		for bad_reporter in (None, object(), MagicMock(spec=[])):
			with self.subTest(reporter=bad_reporter), self.assertRaises(
				error_response.MissingDependencyError
			):
				shell_api.ErrorResponseService(translator, bad_reporter)
		self.assertTrue(issubclass(error_response.MissingDependencyError, TypeError))


if __name__ == "__main__":
	unittest.main()
