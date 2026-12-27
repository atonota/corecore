# SPDX-License-Identifier: MIT
"""CC-P318: open locale and market tags on RUM beacons and per-language zero-result list search counts.

Expected behaviour comes from task CC-P318 and `contracts/platform_core-observability.openapi.yaml`:

- CC-P318-A: the browser sends a RUM beacon with `locale="tr"` and `market="TR"`. The stored
  measurement record carries both fields and adds no user identifier, IP address or browser name.
- CC-P318-B: the browser sends `locale="xx"` (or an unlisted market). The beacon is refused with
  ValidationError and nothing is stored.
- CC-P318-C: a Turkish user's list search returns zero results on the isolated `cc-p318` trial
  site. The `tr` zero-result list search counter increments by one while other languages and
  other company sites stay unchanged.

The tests drive the product from its HTTP entry points (`platform_core.api.observability.collect_rum`,
`platform_core.api.collection.list_records`, `platform_core.observability.server_timing`, and
`platform_core.api.observability.get_metrics`). Only the Frappe framework boundary is stood in
when no bench is installed.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import logging
import re
import sys
import types
import typing
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parents[2]
OBSERVABILITY_CONTRACT = ROOT / "contracts" / "platform_core-observability.openapi.yaml"
LOCALES_CONTRACT = ROOT / "contracts" / "locales.json"


def _has_real_package(package_name: str) -> bool:
	loaded = sys.modules.get(package_name)
	if loaded is not None:
		return hasattr(loaded, "__path__") or getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec(package_name) is not None


REAL_FRAPPE = _has_real_package("frappe")
HAS_PYDANTIC = _has_real_package("pydantic")
HAS_PYPIKA = _has_real_package("pypika")

TRIAL_SITE = "cc-p318.localhost"
TRIAL_COMPANY = "cc-p318"
OTHER_SITE = "cc-p318-other.localhost"
OTHER_COMPANY = "cc-p318-other"
TURKISH_USER = "turkish.member@cc-p318.test"
ENGLISH_USER = "english.member@cc-p318.test"
SAMPLE_DOCTYPE = "CC P318 Sample Invoice"

SAMPLE_LINE = re.compile(
	r"^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(?P<labels>[^}]*)\})? (?P<count>[^ ]+)$"
)
OUT_OF_SCOPE_FIELDS = ("user", "user_id", "ip", "ip_address", "browser", "user_agent")


def _module(name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _passthrough_decorator(*_args, **_kwargs):
	return lambda wrapped_fn: wrapped_fn


class StandInValidationError(Exception):
	http_status_code = 417


class StandInPermissionError(PermissionError):
	http_status_code = 403


class StandInDoesNotExistError(LookupError):
	http_status_code = 404


class StandInHttpResponse:
	def __init__(self, body=b"", *, status: int = 200, content_type: str = "text/plain") -> None:
		self.raw_body = body.encode("utf-8") if isinstance(body, str) else bytes(body)
		self.status_code = status
		self.content_type = content_type
		self.headers = StandInHeaders()

	def get_data(self, *, as_text: bool = False):
		return self.raw_body.decode("utf-8") if as_text else self.raw_body


class StandInHeaders:
	def __init__(self) -> None:
		self._pairs: list[tuple[str, str]] = []

	def add(self, header_name: str, header_text: str) -> None:
		self._pairs.append((header_name, header_text))

	def getlist(self, header_name: str) -> list[str]:
		lowered = header_name.lower()
		return [header_text for key, header_text in self._pairs if key.lower() == lowered]


def _pydantic_stand_in() -> types.ModuleType:
	class PydanticQueryError(ValueError):
		pass

	class FieldSpec:
		def __init__(self, default=None, ge=None, le=None, max_length=None) -> None:
			self.default = default
			self.ge = ge
			self.le = le
			self.max_length = max_length

	class StringConstraints:
		def __init__(self, strip_whitespace=False, min_length=None, max_length=None, pattern=None) -> None:
			self.strip_whitespace = strip_whitespace
			self.min_length = min_length
			self.max_length = max_length
			self.pattern = re.compile(pattern) if isinstance(pattern, str) else pattern

	def _validate_annotated(raw_arg, annotation):
		origin = typing.get_origin(annotation)
		args = typing.get_args(annotation)
		if origin is typing.Union or isinstance(annotation, types.UnionType):
			for branch in args:
				if branch is type(None):
					if raw_arg is None:
						return None
					continue
				try:
					return _validate_annotated(raw_arg, branch)
				except PydanticQueryError:
					continue
			raise PydanticQueryError("Union validation failed.")
		if origin is typing.Literal:
			if raw_arg not in args:
				raise PydanticQueryError("Literal validation failed.")
			return raw_arg
		if origin is typing.Annotated:
			checked = _validate_annotated(raw_arg, args[0])
			for constraint in args[1:]:
				if isinstance(constraint, StringConstraints) and isinstance(checked, str):
					if constraint.strip_whitespace:
						checked = checked.strip()
					if constraint.min_length is not None and len(checked) < constraint.min_length:
						raise PydanticQueryError("String shorter than min_length.")
					if constraint.max_length is not None and len(checked) > constraint.max_length:
						raise PydanticQueryError("String longer than max_length.")
					if constraint.pattern is not None and not constraint.pattern.fullmatch(checked):
						raise PydanticQueryError("String does not match pattern.")
			return checked
		if annotation is str:
			if not isinstance(raw_arg, str):
				raise PydanticQueryError("Expected string.")
			return raw_arg
		if annotation is int:
			if isinstance(raw_arg, bool):
				raise PydanticQueryError("Boolean is not an integer.")
			if isinstance(raw_arg, int):
				return raw_arg
			if isinstance(raw_arg, str) and re.fullmatch(r"[+-]?[0-9]+", raw_arg.strip()):
				return int(raw_arg.strip())
			raise PydanticQueryError("Expected integer.")
		return raw_arg

	class BaseModel:
		model_config: dict = {}

		def __init__(self, **fields) -> None:
			for key, entry in fields.items():
				setattr(self, key, entry)

		@classmethod
		def model_validate(cls, incoming):
			if not isinstance(incoming, dict):
				raise PydanticQueryError("Expected parameter mapping.")
			annotations = {}
			defaults = {}
			for base in reversed(cls.__mro__):
				annotations.update(getattr(base, "__annotations__", {}))
				for attr_name, attr_entry in base.__dict__.items():
					if attr_name in annotations:
						defaults[attr_name] = attr_entry
			if cls.model_config.get("extra") == "forbid" and (set(incoming) - set(annotations)):
				raise PydanticQueryError("Extra parameters are forbidden.")
			validated = {}
			for field_key, annotation in annotations.items():
				spec = defaults.get(field_key, ...)
				field_spec = spec if isinstance(spec, FieldSpec) else None
				if field_key in incoming:
					candidate = _validate_annotated(incoming[field_key], annotation)
				elif field_spec is not None:
					candidate = field_spec.default
				elif spec is not ...:
					candidate = spec
				else:
					raise PydanticQueryError(f"Missing required field {field_key}.")
				if field_spec is not None and candidate is not None:
					if field_spec.ge is not None and candidate < field_spec.ge:
						raise PydanticQueryError("Below minimum.")
					if field_spec.le is not None and candidate > field_spec.le:
						raise PydanticQueryError("Above maximum.")
				validated[field_key] = candidate
			return cls(**validated)

	return _module(
		"pydantic",
		BaseModel=BaseModel,
		ConfigDict=lambda **entries: dict(entries),
		Field=lambda default=None, ge=None, le=None, max_length=None: FieldSpec(
			default=default, ge=ge, le=le, max_length=max_length
		),
		StringConstraints=StringConstraints,
		ValidationError=PydanticQueryError,
	)


def _stand_in_modules() -> dict[str, types.ModuleType]:
	frappe_utils = _module(
		"frappe.utils",
		cint=int,
		cstr=lambda raw: "" if raw is None else str(raw),
		get_system_timezone=lambda: "Europe/Istanbul",
	)
	frappe_model = _module(
		"frappe.model",
		NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break", "HTML", "Button"),
		get_permitted_fields=lambda *_args, **_kwargs: [
			"name",
			"creation",
			"modified",
			"title",
			"status",
		],
		numeric_fieldtypes=("Int", "Long Int", "Float", "Currency", "Percent"),
	)
	frappe_document = _module("frappe.model.document", get_controller=lambda _doctype: None)
	frappe_mod = _module(
		"frappe",
		whitelist=_passthrough_decorator,
		_=lambda text, context=None: text,
		PermissionError=StandInPermissionError,
		ValidationError=StandInValidationError,
		DoesNotExistError=StandInDoesNotExistError,
		TimestampMismatchError=StandInValidationError,
		utils=frappe_utils,
		model=frappe_model,
		local=SimpleNamespace(),
		form_dict={},
	)
	api_pkg = _module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	modules = {
		"frappe": frappe_mod,
		"frappe.utils": frappe_utils,
		"frappe.utils.csvutils": _module("frappe.utils.csvutils", build_csv_response=None),
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=_passthrough_decorator),
		"frappe.model": frappe_model,
		"frappe.model.document": frappe_document,
		"frappe.permissions": _module(
			"frappe.permissions", has_permission=None, is_system_user=lambda _user: False
		),
		"frappe.translate": _module("frappe.translate", get_all_translations=lambda _lang: {}),
		"requests": _module("requests", post=None, RequestException=OSError),
		"werkzeug": _module("werkzeug"),
		"werkzeug.wrappers": _module("werkzeug.wrappers", Response=StandInHttpResponse),
		"platform_core.api": api_pkg,
		"platform_core.shell.http": _module(
			"platform_core.shell.http", conditional_response=None, no_store=None, require_session=None
		),
		"platform_core.shell.cache": _module(
			"platform_core.shell.cache",
			BOOTSTRAP_KEY_PREFIX="platform_core:shell:bootstrap:v3:",
			forget_user_bootstrap=lambda _user: None,
			permission_version=lambda: "cc-p318-perm-v1",
		),
		"platform_core.shell.bootstrap": _module(
			"platform_core.shell.bootstrap",
			compact_bootstrap=lambda payload: payload,
			get_bootstrap=lambda _user: {},
		),
	}
	if not HAS_PYDANTIC:
		modules["pydantic"] = _pydantic_stand_in()
	if not HAS_PYPIKA:
		pypika_terms = _module("pypika.terms", AnalyticFunction=object)
		pypika_functions = _module("pypika.functions", Count=None, Sum=None, Avg=None)
		modules["pypika"] = _module("pypika", functions=pypika_functions, terms=pypika_terms)
		modules["pypika.terms"] = pypika_terms
		modules["pypika.functions"] = pypika_functions
	return modules


def _load_product_modules():
	target_names = (
		"platform_core.observability.rum",
		"platform_core.observability.response_time",
		"platform_core.observability.prometheus",
		"platform_core.observability.server_timing",
		"platform_core.api.observability",
		"platform_core.shell.api",
		"platform_core.shell.list_export",
		"platform_core.shell.collection",
		"platform_core.api.collection",
		"platform_core.shell.session_locale",
		"platform_core.market_gate",
	)
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in target_names]
	with patch.dict(sys.modules, _stand_in_modules()):
		return [importlib.import_module(name) for name in target_names]


(
	rum_module,
	response_time_module,
	prometheus_module,
	server_timing_module,
	observability_api,
	shell_public_api,
	list_export_module,
	collection_module,
	collection_api,
	session_locale_module,
	market_gate_module,
) = _load_product_modules()


def parse_prometheus_samples(exposition: str) -> dict[tuple[str, str], float]:
	samples: dict[tuple[str, str], float] = {}
	for line in exposition.splitlines():
		if not line or line.startswith("#"):
			continue
		matched = SAMPLE_LINE.match(line)
		if matched is None:
			raise AssertionError(f"Invalid Prometheus line: {line!r}")
		samples[(matched["name"], matched["labels"] or "")] = float(matched["count"])
	return samples


class _LogRecordCollector(logging.Handler):
	def __init__(self) -> None:
		super().__init__(level=logging.DEBUG)
		self.messages: list[str] = []

	def emit(self, log_record: logging.LogRecord) -> None:
		self.messages.append(log_record.getMessage())


class _FakeField:
	def __init__(self, fieldname: str, fieldtype: str = "Data") -> None:
		self.fieldname = fieldname
		self.fieldtype = fieldtype
		self.permlevel = 0


class _FakeMeta:
	def __init__(self, doctype: str, *, title_field: str = "title") -> None:
		self.name = doctype
		self.istable = False
		self.issingle = False
		self.is_virtual = False
		self.autoname = "hash"
		self.title_field = title_field
		self._fields = {
			"title": _FakeField("title", "Data"),
			"status": _FakeField("status", "Select"),
		}

	def get_title_field(self) -> str:
		return self.title_field

	def get_valid_columns(self) -> list[str]:
		return ["name", "creation", "modified", "owner", "modified_by", *self._fields]

	def get_masked_fields(self, _parenttype=None) -> list:
		return []

	def get_permissions(self) -> list:
		return [SimpleNamespace(role="Website User", permlevel=0, read=1, if_owner=0)]

	def get_field(self, fieldname: str):
		return self._fields.get(fieldname)


class _TrialSiteDatabase:
	def __init__(self, users: dict[str, str], rows: list[dict[str, str]]) -> None:
		self.users = {email: {"language": lang, "time_zone": "Europe/Istanbul"} for email, lang in users.items()}
		self.rows = list(rows)
		self.defaults: dict[tuple[str, str], str] = {}
		self.system_language: str | None = None

	def exists(self, doctype: str, name=None) -> bool:
		return doctype == "DocType" and name == SAMPLE_DOCTYPE

	def get_value(self, doctype: str, name: str, field: str):
		if doctype == "User":
			return self.users.get(name, {}).get(field)
		return None

	def get_single_value(self, doctype: str, field: str):
		if doctype == "System Settings" and field == "language":
			return self.system_language
		return None

	def get_default(self, key: str, parent: str = "__default"):
		return self.defaults.get((parent, key))


class CCP318TrialSite:
	"""Isolated `cc-p318` trial site exercising RUM collection, list search and Prometheus scrape."""

	def __init__(
		self,
		*,
		site: str = TRIAL_SITE,
		company: str = TRIAL_COMPANY,
		users: dict[str, str] | None = None,
		rows: list[dict[str, str]] | None = None,
	) -> None:
		self.site = site
		self.company = company
		configured_users = users or {TURKISH_USER: "tr", ENGLISH_USER: "en-GB"}
		configured_rows = rows if rows is not None else [
			{"name": "INV-0001", "title": "Ankara Hizmet Faturası", "status": "Open"},
			{"name": "INV-0002", "title": "İzmir Bakım Sözleşmesi", "status": "Open"},
		]
		self.db = _TrialSiteDatabase(configured_users, configured_rows)
		self.rum_logger = logging.getLogger(f"test.cc_p318.rum.{site}")
		self.rum_logger.setLevel(logging.ERROR)
		self.rum_logger.propagate = False
		self.rum_logger.handlers.clear()
		self.collector = _LogRecordCollector()
		self.rum_logger.addHandler(self.collector)
		self.meta = _FakeMeta(SAMPLE_DOCTYPE)

	@staticmethod
	def _throw(message: str, error_cls=StandInValidationError) -> None:
		raise error_cls(message)

	def _filter_rows(self, conditions: list[tuple], fields: list[str]) -> list[dict]:
		matched_rows: list[dict] = []
		for candidate in self.db.rows:
			keep = True
			for fieldname, operator, operand in conditions:
				cell = str(candidate.get(fieldname, ""))
				if operator == "=" and cell != str(operand):
					keep = False
					break
				if operator == "like":
					needle = str(operand).strip("%").replace(r"\%", "%").replace(r"\_", "_")
					if not session_locale_module.search_text_matches(needle, cell, "tr-TR"):
						keep = False
						break
			if keep:
				matched_rows.append({field: candidate.get(field) for field in fields})
		return matched_rows

	def _build_frappe(self, *, user: str, path: str, method: str, query_params: dict) -> SimpleNamespace:
		user_lang = self.db.get_value("User", user, "language") or "en"
		local_ns = SimpleNamespace(
			site=self.site,
			request_site=self.site,
			lang=user_lang.split("-", 1)[0],
			conf={"keycloak_organization_id": self.company},
			session=SimpleNamespace(user=user, data={"site": self.site}),
			request=SimpleNamespace(
				path=path,
				method=method,
				args=dict(query_params),
				remote_addr="198.51.100.24",
				headers={"User-Agent": "Mozilla/5.0 SampleBrowser/1.0"},
			),
			form_dict=dict(query_params),
			response={},
		)
		return SimpleNamespace(
			local=local_ns,
			session=local_ns.session,
			conf=local_ns.conf,
			db=self.db,
			cache=None,
			form_dict=local_ns.form_dict,
			PermissionError=StandInPermissionError,
			ValidationError=StandInValidationError,
			DoesNotExistError=StandInDoesNotExistError,
			_=lambda text, context=None: text,
			throw=self._throw,
			logger=lambda *_args, **_kwargs: self.rum_logger,
			get_roles=lambda _user=None: ["Website User"],
			get_meta=lambda _doctype: self.meta,
			has_permission=lambda *_args, **_kwargs: True,
			get_hooks=lambda *_args, **_kwargs: {},
			get_list=lambda _doctype, *, fields, filters, limit_start=0, limit_page_length=20, **_kw: (
				self._filter_rows(filters, fields)[limit_start : limit_start + limit_page_length]
			),
		)

	def _activate(self, stack: ExitStack, runtime_frappe: SimpleNamespace) -> None:
		stack.enter_context(
			patch.dict(
				sys.modules,
				{
					"frappe": runtime_frappe,
					"platform_core.shell.api": shell_public_api,
					"platform_core.shell.list_export": list_export_module,
				},
			)
		)
		for target in (
			rum_module,
			response_time_module,
			prometheus_module,
			observability_api,
			collection_module,
			collection_api,
			session_locale_module,
			market_gate_module,
		):
			if hasattr(target, "frappe"):
				stack.enter_context(patch.object(target, "frappe", runtime_frappe))
		list_metrics_mod = sys.modules.get("platform_core.shell.list_search_metrics")
		if list_metrics_mod is not None and hasattr(list_metrics_mod, "frappe"):
			stack.enter_context(patch.object(list_metrics_mod, "frappe", runtime_frappe))

	def send_beacon(self, *, session_user: str = "Guest", **beacon) -> dict:
		runtime_frappe = self._build_frappe(
			user=session_user,
			path="/api/method/platform_core.api.observability.collect_rum",
			method="POST",
			query_params={},
		)
		with ExitStack() as stack:
			self._activate(stack, runtime_frappe)
			entry = getattr(observability_api.collect_rum, "__wrapped__", observability_api.collect_rum)
			while hasattr(entry, "__wrapped__"):
				entry = entry.__wrapped__
			return entry(cmd="platform_core.api.observability.collect_rum", **beacon)

	def stored_beacons(self) -> list[dict]:
		return [json.loads(raw_line) for raw_line in self.collector.messages]

	def search_list_records(self, *, user: str, **query_params) -> list[dict]:
		params = {"doctype": SAMPLE_DOCTYPE, "fields": json.dumps(["name", "title"]), **query_params}
		runtime_frappe = self._build_frappe(
			user=user,
			path="/api/method/platform_core.api.collection.list_records",
			method="GET",
			query_params=params,
		)
		with ExitStack() as stack:
			self._activate(stack, runtime_frappe)
			stack.enter_context(patch.object(collection_api, "require_session", lambda: user))
			stack.enter_context(
				patch.object(
					collection_module,
					"get_permitted_fields",
					lambda *_args, **_kwargs: ["name", "creation", "modified", "title", "status"],
				)
			)
			stack.enter_context(
				patch.object(
					list_export_module,
					"list_rules_cover_record_rules",
					return_value=True,
				)
			)
			server_timing_module.start_request_timer()
			entry = getattr(collection_api.list_records, "__wrapped__", collection_api.list_records)
			rows = entry()
			runtime_frappe.local.response = {"message": rows}
			server_timing_module.add_server_timing(
				StandInHttpResponse(json.dumps({"message": rows}), status=200),
				request=runtime_frappe.local.request,
			)
			return rows

	def search_v2_document_list(self, *, user: str, matched_rows: list[dict], **query_params) -> None:
		path = f"/api/v2/document/{SAMPLE_DOCTYPE}"
		runtime_frappe = self._build_frappe(
			user=user,
			path=path,
			method="GET",
			query_params=query_params,
		)
		with ExitStack() as stack:
			self._activate(stack, runtime_frappe)
			server_timing_module.start_request_timer()
			runtime_frappe.local.response = {"data": matched_rows}
			server_timing_module.add_server_timing(
				StandInHttpResponse(json.dumps({"data": matched_rows}), status=200),
			)

	def scrape_metrics(self) -> tuple[str, dict[tuple[str, str], float]]:
		runtime_frappe = self._build_frappe(
			user="service-account-platform-metrics",
			path="/api/method/platform_core.api.observability.get_metrics",
			method="GET",
			query_params={},
		)
		fake_queue_reader = SimpleNamespace(backlog=lambda _site: ())
		fake_identity_api = _module(
			"platform_core.identity.api",
			require_service_token=lambda service: None,
		)
		fake_werkzeug = _module("werkzeug.wrappers", Response=StandInHttpResponse)
		with ExitStack() as stack:
			self._activate(stack, runtime_frappe)
			stack.enter_context(
				patch.dict(
					sys.modules,
					{
						"platform_core.identity.api": fake_identity_api,
						"platform_core.observability.prometheus": prometheus_module,
						"werkzeug.wrappers": fake_werkzeug,
					},
				)
			)
			stack.enter_context(
				patch.object(
					prometheus_module,
					"default_exporter",
					lambda: prometheus_module.PrometheusExporter(
						tracker=response_time_module.default_tracker(),
						queue_reader=fake_queue_reader,
						site_reader=lambda: self.site,
					),
				)
			)
			entry = getattr(observability_api.get_metrics, "__wrapped__", observability_api.get_metrics)
			while hasattr(entry, "__wrapped__"):
				entry = entry.__wrapped__
			http_reply = entry(cmd="platform_core.api.observability.get_metrics")
			exposition = http_reply.get_data(as_text=True)
			return exposition, parse_prometheus_samples(exposition)


class TestCCP318LocaleMarketObservability(unittest.TestCase):
	def setUp(self) -> None:
		response_time_module.default_tracker().clear(TRIAL_COMPANY)
		response_time_module.default_tracker().clear(OTHER_COMPANY)
		clear_fn = getattr(shell_public_api, "clear_zero_result_searches", None)
		if callable(clear_fn):
			clear_fn(TRIAL_COMPANY)
			clear_fn(OTHER_COMPANY)

	def test_cc_p318_a_beacon_with_tr_locale_and_tr_market_carries_both_fields(self) -> None:
		site = CCP318TrialSite()
		reply = site.send_beacon(
			session_user=TURKISH_USER,
			route="/panel/invoices/:name",
			metrics={"LCP": 1420.5, "INP": 84, "CLS": 0.02},
			sample_rate=0.5,
			navigation_type="navigate",
			locale="tr",
			market="TR",
		)
		self.assertEqual(reply, {"stored": True})
		records = site.stored_beacons()
		self.assertEqual(
			records,
			[
				{
					"route": "/panel/invoices/:name",
					"metrics": {"LCP": 1420.5, "INP": 84, "CLS": 0.02},
					"sample_rate": 0.5,
					"navigation_type": "navigate",
					"locale": "tr",
					"market": "TR",
				}
			],
		)
		serialized = json.dumps(records[0])
		self.assertNotIn(TURKISH_USER, serialized)
		self.assertNotIn("198.51.100.24", serialized)
		self.assertNotIn("SampleBrowser", serialized)
		for forbidden_key in OUT_OF_SCOPE_FIELDS:
			self.assertNotIn(forbidden_key, records[0])

		# Open BCP-47 region tag (`en-GB`) in open market `TR` and legacy beacons without tags work too.
		site.send_beacon(route="/panel", metrics={"TTFB": 45}, locale="en-GB", market="TR")
		site.send_beacon(route="/panel", metrics={"TTFB": 30})
		self.assertEqual(site.stored_beacons()[1]["locale"], "en-GB")
		self.assertEqual(site.stored_beacons()[1]["market"], "TR")
		self.assertNotIn("locale", site.stored_beacons()[2])
		self.assertNotIn("market", site.stored_beacons()[2])

	def test_cc_p318_b_unlisted_xx_locale_and_unlisted_markets_are_refused(self) -> None:
		site = CCP318TrialSite()
		with self.assertRaises(StandInValidationError if not REAL_FRAPPE else Exception) as caught:
			site.send_beacon(
				route="/panel/invoices",
				metrics={"LCP": 980},
				locale="xx",
				market="TR",
			)
		self.assertNotIn("field that is not allowed", str(caught.exception))
		self.assertEqual(site.stored_beacons(), [])

		for bad_locale in ("de", "xx-TR", "TR", "tr_TR", "", "tr ", None, 42, True, ["tr"]):
			with self.subTest(bad_locale=bad_locale):
				with self.assertRaises(Exception):
					site.send_beacon(route="/panel", metrics={"LCP": 500}, locale=bad_locale)

		for bad_market in ("XX", "DE", "US", "tr", "", " TR ", None, 42, True, ["TR"]):
			with self.subTest(bad_market=bad_market):
				with self.assertRaises(Exception):
					site.send_beacon(route="/panel", metrics={"LCP": 500}, market=bad_market)

		for forbidden_field in OUT_OF_SCOPE_FIELDS:
			with self.subTest(forbidden_field=forbidden_field):
				with self.assertRaises(Exception):
					site.send_beacon(
						route="/panel",
						metrics={"LCP": 500},
						locale="tr",
						market="TR",
						**{forbidden_field: "blocked"},
					)
		self.assertEqual(site.stored_beacons(), [])

	def test_rum_cleaner_accepts_injected_open_catalogs_without_hardcoding(self) -> None:
		cleaner_cls = getattr(rum_module, "RumBeaconCleaner", None)
		self.assertIsNotNone(cleaner_cls, "RumBeaconCleaner must accept constructor-injected catalogs")
		cleaner = cleaner_cls(
			open_languages=lambda: ("de",),
			open_markets=lambda: ("DE",),
		)
		cleaned = cleaner.clean(
			{"route": "/panel", "metrics": {"LCP": 300}, "locale": "de", "market": "DE"}
		)
		self.assertEqual(cleaned["locale"], "de")
		self.assertEqual(cleaned["market"], "DE")
		with self.assertRaises(Exception):
			cleaner.clean({"route": "/panel", "metrics": {"LCP": 300}, "locale": "tr", "market": "DE"})

	def test_cc_p318_c_turkish_zero_result_list_search_increments_tr_counter(self) -> None:
		site = CCP318TrialSite()
		other_site = CCP318TrialSite(site=OTHER_SITE, company=OTHER_COMPANY)

		_initial_body, initial_samples = site.scrape_metrics()
		self.assertEqual(
			initial_samples.get(("platform_list_search_zero_results_total", 'locale="tr"')),
			0.0,
		)
		self.assertEqual(
			initial_samples.get(("platform_list_search_zero_results_total", 'locale="en"')),
			0.0,
		)

		# 1. Turkish user searches with a LIKE filter (panel `toListRequest` wire format) -> 0 rows -> tr + 1.
		empty_rows = site.search_list_records(
			user=TURKISH_USER,
			filters=json.dumps([["title", "like", "%bulunmayan%"]]),
		)
		self.assertEqual(empty_rows, [])

		exposition, after_first = site.scrape_metrics()
		self.assertEqual(
			after_first[("platform_list_search_zero_results_total", 'locale="tr"')],
			1.0,
		)
		self.assertEqual(
			after_first[("platform_list_search_zero_results_total", 'locale="en"')],
			0.0,
		)

		# 2. Turkish user searches and finds a matching row -> counter stays 1.
		found_rows = site.search_list_records(
			user=TURKISH_USER,
			filters=json.dumps([["title", "like", "%Ankara%"]]),
		)
		self.assertEqual(len(found_rows), 1)
		_unused_body, after_match = site.scrape_metrics()
		self.assertEqual(
			after_match[("platform_list_search_zero_results_total", 'locale="tr"')],
			1.0,
		)

		# 3. Unfiltered empty list and second-page scroll are not zero-result searches -> counter stays 1.
		empty_table_site = CCP318TrialSite(rows=[])
		self.assertEqual(empty_table_site.search_list_records(user=TURKISH_USER), [])
		self.assertEqual(
			site.search_list_records(
				user=TURKISH_USER,
				filters=json.dumps([["title", "like", "%Ankara%"]]),
				limit_start=20,
			),
			[],
		)
		_unused_body, after_non_search = site.scrape_metrics()
		self.assertEqual(
			after_non_search[("platform_list_search_zero_results_total", 'locale="tr"')],
			1.0,
		)

		# 4. Direct `search` parameter and `/api/v2/document/<doctype>` zero-result search each increment by 1.
		self.assertEqual(site.search_list_records(user=TURKISH_USER, search="olmayan kayıt"), [])
		site.search_v2_document_list(
			user=TURKISH_USER,
			matched_rows=[],
			filters=json.dumps([["title", "like", "%yok%"]]),
		)
		exposition, after_all = site.scrape_metrics()
		self.assertEqual(
			after_all[("platform_list_search_zero_results_total", 'locale="tr"')],
			3.0,
		)
		self.assertEqual(
			after_all[("platform_list_search_zero_results_total", 'locale="en"')],
			0.0,
		)

		# 5. English user zero-result search increments `en` only; unlisted `_lang=xx` creates no `xx` label.
		self.assertEqual(
			site.search_list_records(
				user=ENGLISH_USER,
				filters=json.dumps([["title", "like", "%nonexistent%"]]),
			),
			[],
		)
		self.assertEqual(
			site.search_list_records(
				user=TURKISH_USER,
				_lang="xx",
				filters=json.dumps([["title", "like", "%bulunmaz%"]]),
			),
			[],
		)
		exposition, after_languages = site.scrape_metrics()
		self.assertEqual(
			after_languages[("platform_list_search_zero_results_total", 'locale="tr"')],
			4.0,
		)
		self.assertEqual(
			after_languages[("platform_list_search_zero_results_total", 'locale="en"')],
			1.0,
		)
		self.assertNotIn('locale="xx"', exposition)

		# 6. Tenant isolation and privacy: other company stays 0; no personal or query text appears.
		_other_body, other_samples = other_site.scrape_metrics()
		self.assertEqual(
			other_samples[("platform_list_search_zero_results_total", 'locale="tr"')],
			0.0,
		)
		for secret_marker in (
			TURKISH_USER,
			ENGLISH_USER,
			TRIAL_COMPANY,
			"198.51.100.24",
			"SampleBrowser",
			"bulunmayan",
			"olmayan",
			SAMPLE_DOCTYPE,
		):
			self.assertNotIn(secret_marker, exposition)

	def test_zero_result_tracker_takes_collaborators_from_constructor(self) -> None:
		store = shell_public_api.InMemoryZeroResultSearchStore()
		tracker = shell_public_api.ZeroResultSearchTracker(
			store=store,
			company_reader=lambda: "cc-p318-unit",
			language_reader=lambda _user, _codes: "tr",
			open_languages=lambda: ("en", "tr"),
		)
		self.assertEqual(tracker.counts("cc-p318-unit"), {"en": 0, "tr": 0})
		self.assertEqual(tracker.record_zero_result(user=TURKISH_USER), "tr")
		self.assertEqual(tracker.counts("cc-p318-unit"), {"en": 0, "tr": 1})
		self.assertEqual(tracker.counts("cc-p318-second"), {"en": 0, "tr": 0})
		tracker.clear("cc-p318-unit")
		self.assertEqual(tracker.counts("cc-p318-unit"), {"en": 0, "tr": 0})

	def test_observability_contract_declares_locale_market_and_zero_result_metric(self) -> None:
		contract_text = OBSERVABILITY_CONTRACT.read_text(encoding="utf-8")
		locales_payload = json.loads(LOCALES_CONTRACT.read_text(encoding="utf-8"))
		self.assertIn("locale:", contract_text)
		self.assertIn("market:", contract_text)
		self.assertIn("platform_list_search_zero_results_total", contract_text)
		for open_lang in locales_payload["open_languages"]:
			self.assertIn(f'locale="{open_lang}"', contract_text)


if __name__ == "__main__":
	unittest.main()
