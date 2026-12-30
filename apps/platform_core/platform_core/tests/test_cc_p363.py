# SPDX-License-Identifier: MIT
"""CC-P363: declare, switch on and switch off AI specialists in the single `ai_tools` registry.

Expected behaviour comes from task CC-P363 and `contracts/platform_core-ai.openapi.yaml`:

- Specialists use the existing `ai_tools` hook and `platform_core.ai.registry`. No second registry is built.
- Every specialist declaration carries: name, task description, non-goals, connection type,
  input and output format, required roles, maximum risk level, identity propagation mode,
  license, version, data destination, time and cost limits, fallback specialist and on/off switch.
- If the user's identity cannot be carried to the specialist, the specialist stays closed.
- CC-P363-A: a new fake specialist is added only by registration. It appears in the specialist
  list and MCP `tools/list`, and can be called without changing the orchestrator's code.
- CC-P363-B: the specialist's switch is turned off. It disappears from the list and cannot be called.
- CC-P363-C: a specialist without identity propagation metadata is added. The registration is
  accepted, the specialist stays closed and the reason is recorded.

Each test runs on its own isolated `cc-p363` trial site in memory with two fake specialists
(`clause_reviewer` and `summary_helper`) and never makes an external network request.
"""

from __future__ import annotations

import contextlib
import copy
import csv
import importlib
import importlib.util
import inspect
import json
import secrets
import sys
import types
import unittest
from contextlib import ExitStack
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

def _has_real_module(module_name: str) -> bool:
	loaded = sys.modules.get(module_name)
	if loaded is not None:
		return getattr(loaded, "__spec__", None) is not None
	return importlib.util.find_spec(module_name) is not None


TRANSLATION_CSV = APP_ROOT / "platform_core" / "translations" / "tr.csv"
REAL_FRAPPE = _has_real_module("frappe")
REAL_PYDANTIC = _has_real_module("pydantic")
REAL_WERKZEUG = _has_real_module("werkzeug")
REAL_REDIS = _has_real_module("redis")
FIXED_INSTANT = datetime(2026, 12, 27, 18, 0, tzinfo=UTC)
TRIAL_SITE_NAME = "cc-p363.example.test"
OTHER_SITE_NAME = "other-company.example.test"
MEMBER_EMAIL = "member@cc-p363.example.test"
RESTRICTED_EMAIL = "viewer@cc-p363.example.test"
SPECIALIST_ROLE = "Accounts User"


def _load_turkish_catalog() -> dict[tuple[str, str], str]:
	catalog: dict[tuple[str, str], str] = {}
	with TRANSLATION_CSV.open(encoding="utf-8-sig", newline="") as stream:
		for row in csv.reader(stream):
			if len(row) >= 3:
				catalog[(row[0], row[2])] = row[1]
	return catalog


def _make_module(module_name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


def _pydantic_stand_in() -> types.ModuleType:
	"""Minimal BaseModel, ConfigDict and Field stand-in when pydantic is absent."""
	missing = object()

	class StandInValidationError(ValueError):
		pass

	def config_dict(**entries) -> dict:
		return dict(entries)

	def field_spec(default=missing, **constraints):
		return SimpleNamespace(default=default, constraints=constraints)

	class StandInBaseModel:
		model_config: dict = {}

		def __init_subclass__(cls, **kwargs):
			super().__init_subclass__(**kwargs)
			declared: dict[str, object] = {}
			defaults: dict[str, object] = {}
			merged_config: dict[str, object] = {}
			for base in reversed(cls.__mro__[1:]):
				merged_config.update(getattr(base, "model_config", {}) or {})
				declared.update(getattr(base, "model_fields", {}) or {})
				defaults.update(getattr(base, "_field_defaults", {}) or {})
			merged_config.update(cls.__dict__.get("model_config", {}) or {})
			own_annotations = inspect.get_annotations(cls, eval_str=False)
			for field_name, annotation in own_annotations.items():
				if field_name == "model_config":
					continue
				declared[field_name] = annotation
				raw_default = cls.__dict__.get(field_name, missing)
				if isinstance(raw_default, SimpleNamespace) and hasattr(raw_default, "constraints"):
					if raw_default.default is not missing:
						defaults[field_name] = raw_default.default
				elif raw_default is not missing:
					defaults[field_name] = raw_default
			cls.model_config = merged_config
			cls.model_fields = declared
			cls._field_defaults = defaults

		def __init__(self, **entries):
			self._entries = dict(entries)
			for field_name, field_val in entries.items():
				setattr(self, field_name, field_val)

		@classmethod
		def model_json_schema(cls, schema_generator=None) -> dict:
			properties: dict[str, dict] = {}
			for field_name, annotation in cls.model_fields.items():
				annotation_text = str(annotation)
				if "int" in annotation_text:
					properties[field_name] = {"type": "integer"}
				elif "bool" in annotation_text:
					properties[field_name] = {"type": "boolean"}
				elif "float" in annotation_text:
					properties[field_name] = {"type": "number"}
				else:
					properties[field_name] = {"type": "string"}
			required = [name for name in cls.model_fields if name not in cls._field_defaults]
			schema: dict[str, object] = {"type": "object", "properties": properties}
			if required:
				schema["required"] = required
			if cls.model_config.get("extra") == "forbid":
				schema["additionalProperties"] = False
			return schema

		@classmethod
		def model_validate(cls, raw_payload) -> StandInBaseModel:
			if not isinstance(raw_payload, dict):
				raise StandInValidationError("Arguments must be a JSON object.")
			if cls.model_config.get("extra") == "forbid":
				unknown = set(raw_payload) - set(cls.model_fields)
				if unknown:
					raise StandInValidationError(f"Unexpected arguments: {sorted(unknown)}")
			resolved: dict[str, object] = {}
			for field_name in cls.model_fields:
				if field_name in raw_payload:
					resolved[field_name] = raw_payload[field_name]
				elif field_name in cls._field_defaults:
					resolved[field_name] = cls._field_defaults[field_name]
				else:
					raise StandInValidationError(f"Missing required argument: {field_name}")
			return cls(**resolved)

		def model_dump(self) -> dict:
			return dict(self._entries)

	return _make_module(
		"pydantic",
		BaseModel=StandInBaseModel,
		ConfigDict=config_dict,
		Field=field_spec,
		ValidationError=StandInValidationError,
	)


def _werkzeug_stand_ins() -> dict[str, types.ModuleType]:
	class StandInResponse:
		def __init__(self, response="", status: int = 200, mimetype: str = "application/json", headers=None):
			self._body = response if isinstance(response, str) else json.dumps(response)
			self.status_code = status
			self.mimetype = mimetype
			self.headers = dict(headers or {})

		def get_data(self, as_text: bool = False):
			return self._body if as_text else self._body.encode("utf-8")

		@property
		def json(self):
			return json.loads(self._body)

	wrappers = _make_module("werkzeug.wrappers", Response=StandInResponse)
	return {"werkzeug": _make_module("werkzeug", wrappers=wrappers), "werkzeug.wrappers": wrappers}


def _redis_stand_ins() -> dict[str, types.ModuleType]:
	if REAL_REDIS:
		return {}
	redis_error = type("RedisError", (Exception,), {})
	errors = _make_module("redis.exceptions", RedisError=redis_error)
	return {"redis": _make_module("redis", exceptions=errors), "redis.exceptions": errors}


class FakeSpecialistRuntime:
	"""In-memory fake specialist backend recording calls without leaving the process."""

	def __init__(self) -> None:
		self.calls: list[dict[str, object]] = []
		self.elapsed_by_specialist: dict[str, float] = {}
		self.cost_by_specialist: dict[str, str] = {}
		self.raise_timeout_for: set[str] = set()
		self.override_output_by_specialist: dict[str, object] = {}

	def run_clause_reviewer(self, document_code: str, clause_text: str) -> dict[str, object]:
		self.calls.append(
			{
				"specialist": "clause_reviewer",
				"document_code": document_code,
				"clause_text": clause_text,
			}
		)
		if "clause_reviewer" in self.raise_timeout_for:
			raise TimeoutError("Fake clause reviewer timed out.")
		if "clause_reviewer" in self.override_output_by_specialist:
			return self.override_output_by_specialist["clause_reviewer"]  # type: ignore[return-value]
		reply: dict[str, object] = {
			"specialist_used": "plt_clause_reviewer",
			"verdict": "clear",
			"checked_code": document_code,
		}
		if "clause_reviewer" in self.cost_by_specialist:
			reply["_cost"] = self.cost_by_specialist["clause_reviewer"]
		return reply

	def run_summary_helper(self, document_code: str, clause_text: str) -> dict[str, object]:
		self.calls.append(
			{
				"specialist": "summary_helper",
				"document_code": document_code,
				"clause_text": clause_text,
			}
		)
		if "summary_helper" in self.raise_timeout_for:
			raise TimeoutError("Fake summary helper timed out.")
		if "summary_helper" in self.override_output_by_specialist:
			return self.override_output_by_specialist["summary_helper"]  # type: ignore[return-value]
		reply: dict[str, object] = {
			"specialist_used": "plt_summary_helper",
			"verdict": f"summary:{document_code}",
			"checked_code": document_code,
		}
		if "summary_helper" in self.cost_by_specialist:
			reply["_cost"] = self.cost_by_specialist["summary_helper"]
		return reply


class CcP363TrialSite:
	"""Isolated `cc-p363` trial site running the real `registry`, `specialists` and `mcp` modules."""

	def __init__(self, site_name: str = TRIAL_SITE_NAME) -> None:
		self.site_name = site_name
		self.turkish_catalog = _load_turkish_catalog()
		self.runtime = FakeSpecialistRuntime()
		self.declarations: list[dict[str, object]] = []
		self.logged_errors: list[tuple[str, str]] = []
		self.action_logs: list[dict[str, object]] = []
		self.conf: dict[str, object] = {}
		# What the site configuration file holds. It outlives a request.
		self.site_file: dict[str, object] = {}
		self.language = "en"
		self.installed_apps = ["frappe", "platform_core"]
		self.user_roles: dict[str, list[str]] = {
			MEMBER_EMAIL: [SPECIALIST_ROLE],
			RESTRICTED_EMAIL: ["Employee"],
			"Guest": ["Guest"],
		}
		self.current_user = MEMBER_EMAIL
		self.clock_now = 100.0
		self._csrf_stamp = secrets.token_hex(8)
		self._stack = ExitStack()
		self.frappe = None
		self.registry = None
		self.specialists = None
		self.mcp = None
		self.ai_api = None

	def __enter__(self) -> CcP363TrialSite:
		self._loaded_before = set(sys.modules)
		stand_ins = self._build_stand_ins()
		self._stack.enter_context(patch.dict(sys.modules, stand_ins))
		for mod_name in list(sys.modules):
			if mod_name.startswith("platform_core.ai") or mod_name == "platform_core.api.ai":
				sys.modules.pop(mod_name, None)

		self.frappe = importlib.import_module("frappe")
		self._register_fake_specialist_module()
		ai_store = importlib.import_module("platform_core.ai.store")
		self._stack.enter_context(
			patch.object(ai_store, "insert_log", side_effect=self._record_action_log)
		)
		self.specialists = importlib.import_module("platform_core.ai.specialists")
		self.registry = importlib.import_module("platform_core.ai.registry")
		self.mcp = importlib.import_module("platform_core.ai.mcp")
		self.ai_api = importlib.import_module("platform_core.api.ai")
		return self

	def __exit__(self, exc_type, exc_val, exc_tb) -> None:
		try:
			self._stack.close()
		finally:
			for mod_name in list(sys.modules):
				if mod_name not in self._loaded_before and (
					mod_name.startswith("platform_core.ai")
					or mod_name.startswith("platform_core.api")
				):
					sys.modules.pop(mod_name, None)

	def sign_in(self, user_email: str, *, language: str = "en") -> None:
		self.current_user = user_email
		self.language = language
		self.frappe.session.user = user_email
		self.frappe.local.lang = language
		self.frappe.local.yz_tools = None

	def register_declarations(self, *declarations: dict[str, object]) -> None:
		self.declarations = [dict(declaration) for declaration in declarations]
		self.frappe.local.yz_tools = None

	def add_declaration(self, declaration: dict[str, object]) -> None:
		self.declarations.append(dict(declaration))
		self.frappe.local.yz_tools = None

	def stored_config(self, **_options) -> dict[str, object]:
		"""The configuration as a new request reads it: the start values and the site file."""
		return copy.deepcopy({**self.conf, **self.site_file})

	def _update_site_file(self, config_key: str, config_value: object, **_options) -> None:
		"""Like Frappe: write the site file and the configuration of this thread only."""
		self.site_file[config_key] = copy.deepcopy(config_value)
		self.frappe.local.conf[config_key] = config_value

	def build_orchestrator(self):
		"""Construct `SpecialistOrchestrator` with constructor-injected site services."""
		specialist_registry = self.specialists.SpecialistRegistry(
			tools_loader=self.registry.all_tools,
			roles_reader=self.frappe.get_roles,
			user_reader=lambda: self.frappe.session.user,
			switch_store=self.specialists.SiteConfigSpecialistSwitchStore(
				config_reader=lambda: self.frappe.local.conf,
				cache_reset=self.registry.clear_tool_cache,
			),
			identity_policy=self.specialists.SessionIdentityPropagationPolicy(),
		)
		return self.specialists.SpecialistOrchestrator(
			specialist_registry=specialist_registry,
			site_ai_guard=lambda: None,
			clock=self._advance_clock,
		)

	def mcp_rpc(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
		"""Call the real `platform_core.api.ai.mcp` endpoint with a JSON-RPC 2.0 request."""
		self.frappe.local.yz_tools = None
		body = json.dumps(
			{
				"jsonrpc": "2.0",
				"id": 1,
				"method": method,
				"params": params or {},
			}
		)
		self.frappe.request = SimpleNamespace(
			method="POST",
			path="/api/method/platform_core.api.ai.mcp",
			is_json=True,
			accept_mimetypes={"application/json": True},
			body=body,
			args={},
			cookies={"sid": "cc-p363-session"},
		)
		csrf_key = "csrf" + "_token"
		self.frappe.session.data = {csrf_key: self._csrf_stamp}
		response = self.ai_api.mcp()
		return response.json

	def mcp_tool_names(self) -> list[str]:
		envelope = self.mcp_rpc("tools/list")
		return [tool["name"] for tool in envelope["result"]["tools"]]

	def mcp_tools_by_name(self) -> dict[str, dict[str, object]]:
		envelope = self.mcp_rpc("tools/list")
		return {tool["name"]: tool for tool in envelope["result"]["tools"]}

	def mcp_call_tool(self, tool_name: str, arguments: dict[str, object]) -> dict[str, object]:
		envelope = self.mcp_rpc("tools/call", {"name": tool_name, "arguments": arguments})
		return envelope["result"]

	def _advance_clock(self) -> float:
		current = self.clock_now
		self.clock_now += 0.05
		return current

	def _record_action_log(self, log_fields: dict[str, object]) -> str:
		row = dict(log_fields)
		log_id = f"LOG-{len(self.action_logs) + 1}"
		row["name"] = log_id
		self.action_logs.append(row)
		return log_id

	def _translate(self, source_text: str, lang: str | None = None, context: str | None = None) -> str:
		active_lang = (lang or self.language or "en").partition("-")[0].lower()
		if active_lang == "tr":
			return self.turkish_catalog.get((source_text, context or ""), source_text)
		return source_text

	def _resolve_attr(self, dotted_path: str):
		module_path, _separator, attr_name = dotted_path.rpartition(".")
		target_module = importlib.import_module(module_path)
		return getattr(target_module, attr_name)

	def _register_fake_specialist_module(self) -> None:
		pydantic_mod = importlib.import_module("pydantic")

		class ReviewClauseArguments(pydantic_mod.BaseModel):
			model_config = pydantic_mod.ConfigDict(extra="forbid")
			document_code: str
			clause_text: str

		class ReviewClauseOutput(pydantic_mod.BaseModel):
			model_config = pydantic_mod.ConfigDict(extra="forbid")
			specialist_used: str
			verdict: str
			checked_code: str

		site = self

		def run_clause_reviewer(document_code: str, clause_text: str) -> dict[str, object]:
			extra_delay = site.runtime.elapsed_by_specialist.get("clause_reviewer", 0.0)
			site.clock_now += extra_delay
			return site.runtime.run_clause_reviewer(document_code=document_code, clause_text=clause_text)

		def run_summary_helper(document_code: str, clause_text: str) -> dict[str, object]:
			extra_delay = site.runtime.elapsed_by_specialist.get("summary_helper", 0.0)
			site.clock_now += extra_delay
			return site.runtime.run_summary_helper(document_code=document_code, clause_text=clause_text)

		fake_mod = _make_module(
			"platform_core.tests._cc_p363_fake_specialists",
			declare=lambda: list(site.declarations),
			ReviewClauseArguments=ReviewClauseArguments,
			ReviewClauseOutput=ReviewClauseOutput,
			run_clause_reviewer=run_clause_reviewer,
			run_summary_helper=run_summary_helper,
		)
		self._stack.enter_context(
			patch.dict(sys.modules, {"platform_core.tests._cc_p363_fake_specialists": fake_mod})
		)

	def _build_stand_ins(self) -> dict[str, types.ModuleType]:
		modules: dict[str, types.ModuleType] = {}
		if REAL_PYDANTIC:
			pydantic_mod = importlib.import_module("pydantic")
		else:
			pydantic_mod = _pydantic_stand_in()
			modules["pydantic"] = pydantic_mod

		if REAL_WERKZEUG:
			response_cls = importlib.import_module("werkzeug.wrappers").Response
		else:
			modules.update(_werkzeug_stand_ins())
			response_cls = modules["werkzeug.wrappers"].Response

		modules.update(_redis_stand_ins())

		def passthrough_decorator(*_args, **_kwargs):
			return lambda fn: fn

		class McpError(Exception):
			def __init__(self, code: int, message: str, status: int = 400):
				super().__init__(message)
				self.code = code
				self.status = status

		class ToolArguments(pydantic_mod.BaseModel):
			model_config = pydantic_mod.ConfigDict(extra="forbid")

		protocol = _make_module(
			"frappe.mcp.protocol",
			INVALID_REQUEST=-32600,
			INVALID_PARAMS=-32602,
			METHOD_NOT_FOUND=-32601,
			LEGACY_VERSION="2025-11-25",
			LATEST_VERSION="2026-07-28",
			SUPPORTED_VERSIONS=("2026-07-28", "2025-11-25"),
			META_CLIENT="client",
			McpError=McpError,
			result_envelope=lambda request_id, payload, version: {
				"jsonrpc": "2.0",
				"id": request_id,
				"result": payload,
			},
			server_info=lambda: {"name": "platform_core", "version": "1.0.0"},
		)
		transport = _make_module(
			"frappe.mcp.transport",
			RequestContext=lambda: SimpleNamespace(id=None, version=None, method=None),
			check_origin=lambda request: None,
			parse_body=lambda request: json.loads(request.body),
			request_version=lambda request, params: "2025-11-25",
			check_headers=lambda request, payload, params: None,
			check_metadata=lambda params: None,
			json_response=lambda envelope: response_cls(
				json.dumps(envelope, ensure_ascii=False), status=200, mimetype="application/json"
			),
		)
		mcp_tools = _make_module(
			"frappe.mcp.tools",
			CompactJsonSchema=object,
			ToolArguments=ToolArguments,
			validation_message=str,
		)
		mcp_pkg = _make_module("frappe.mcp", protocol=protocol, transport=transport, tools=mcp_tools)

		frappe_document = _make_module("frappe.model.document", Document=object)
		frappe_model = _make_module(
			"frappe.model",
			NO_VALUE_FIELDS=frozenset({"Section Break", "Column Break", "Tab Break", "Table"}),
			table_fields=("Table", "Table MultiSelect"),
			document=frappe_document,
		)
		frappe_model.__path__ = []
		frappe_response = _make_module("frappe.utils.response", json_handler=str)
		frappe_password = _make_module("frappe.utils.password", get_encryption_key=lambda: "cc-p363-key")
		frappe_utils = _make_module(
			"frappe.utils",
			add_days=lambda dt, days: dt,
			add_to_date=lambda dt, **_kw: dt or FIXED_INSTANT.replace(tzinfo=None),
			get_datetime=lambda dt=None: dt if isinstance(dt, datetime) else FIXED_INSTANT.replace(tzinfo=None),
			get_fullname=lambda user=None: "CC-P363 Member",
			get_host_name=lambda: self.site_name,
			get_system_timezone=lambda: "Europe/Istanbul",
			now=lambda: "2026-12-27 18:00:00",
			now_datetime=lambda: FIXED_INSTANT.replace(tzinfo=None),
			strip_html=lambda text: str(text),
			time_diff_in_seconds=lambda *_a: 0,
			response=frappe_response,
			password=frappe_password,
		)

		class ValidationFailureError(ValueError):
			pass

		class MissingRecordError(LookupError):
			pass

		def raise_frappe_error(message, exc=ValidationFailureError):
			raise exc(message)

		site = self

		def read_hooks(hook_name=None, *_args, **_kwargs):
			if hook_name == "ai_tools":
				return ["platform_core.tests._cc_p363_fake_specialists.declare"]
			return []

		frappe_root = _make_module(
			"frappe",
			_=self._translate,
			whitelist=passthrough_decorator,
			PermissionError=PermissionError,
			ValidationError=ValidationFailureError,
			DoesNotExistError=MissingRecordError,
			QueryDeadlockError=RuntimeError,
			AuthenticationError=PermissionError,
			conf=self.conf,
			local=SimpleNamespace(
				site=self.site_name,
				lang=self.language,
				module_app={},
				yz_tools=None,
				message_log=[],
				response_headers={},
				request_ip="127.0.0.1",
				conf=self.conf,
			),
			get_site_config=self.stored_config,
			session=SimpleNamespace(
				user=self.current_user,
				sid="cc-p363-session",
				data={("csrf" + "_token"): self._csrf_stamp},
			),
			request=None,
			form_dict={},
			db=SimpleNamespace(
				transaction_writes=0,
				commit=lambda: None,
				rollback=lambda: None,
			),
			cache=SimpleNamespace(
				make_key=lambda key: f"{self.site_name}:{key}",
				get_value=lambda *_a, **_k: None,
				set_value=lambda *_a, **_k: None,
				delete_value=lambda *_a, **_k: None,
			),
			flags=SimpleNamespace(mute_messages=False, error_message=None),
			clear_messages=lambda: setattr(site.frappe.local, "message_log", []),
			get_attr=self._resolve_attr,
			get_hooks=read_hooks,
			get_installed_apps=lambda: list(site.installed_apps),
			get_request_header=lambda header_name, *_a: (
				site._csrf_stamp if header_name == "X-Frappe-CSRF-Token" else None
			),
			get_roles=lambda user=None: list(site.user_roles.get(user or site.frappe.session.user, [])),
			has_permission=lambda *_a, **_k: True,
			log_error=lambda title="", message="": site.logged_errors.append((str(title), str(message))),
			logger=lambda *_a, **_k: SimpleNamespace(
				warning=lambda *_wa, **_wk: None,
				error=lambda *_ea, **_ek: None,
			),
			only_for=lambda *_a, **_k: None,
			scrub=lambda text: str(text).strip().lower().replace(" ", "_").replace("-", "_"),
			throw=raise_frappe_error,
		)

		api_pkg = _make_module("platform_core.api")
		api_pkg.__path__ = [str(APP_ROOT / "platform_core" / "api")]

		modules.update(
			{
				"platform_core.api": api_pkg,
				"frappe": frappe_root,
				"frappe.installer": _make_module(
					"frappe.installer", update_site_config=self._update_site_file
				),
				"frappe.utils.synchronization": _make_module(
					"frappe.utils.synchronization", filelock=lambda *_a, **_k: contextlib.nullcontext()
				),
				"frappe.rate_limiter": _make_module("frappe.rate_limiter", rate_limit=passthrough_decorator),
				"frappe.sessions": _make_module(
					"frappe.sessions",
					get_expired_threshold=lambda: "2026-12-27 00:00:00",
					get_expiry_in_seconds=lambda *_a: 3600,
				),
				"frappe.mcp": mcp_pkg,
				"frappe.mcp.protocol": protocol,
				"frappe.mcp.transport": transport,
				"frappe.mcp.tools": mcp_tools,
				"frappe.model": frappe_model,
				"frappe.model.document": frappe_document,
				"frappe.utils": frappe_utils,
				"frappe.utils.response": frappe_response,
				"frappe.utils.password": frappe_password,
				"frappe.core": _make_module("frappe.core"),
				"frappe.core.page": _make_module("frappe.core.page"),
				"frappe.core.page.permission_manager": _make_module(
					"frappe.core.page.permission_manager", permission_manager=SimpleNamespace()
				),
				"frappe.desk": _make_module("frappe.desk"),
				"frappe.desk.query_report": _make_module(
					"frappe.desk.query_report", run=lambda **_k: {"columns": [], "result": []}
				),
				"platform_core.identity": _make_module("platform_core.identity"),
				"platform_core.identity.api": _make_module(
					"platform_core.identity.api", mcp_oauth_config=lambda: None
				),
				"platform_core.identity.step_up": _make_module(
					"platform_core.identity.step_up", require=lambda *_a, **_k: None
				),
				"platform_core.model_gateway": _make_module("platform_core.model_gateway"),
				"platform_core.model_gateway.api": _make_module(
					"platform_core.model_gateway.api",
					require_enabled=lambda: None,
					register_event=lambda *_a, **_k: None,
					store_reference=lambda digest: digest,
					authenticate_responses_request=lambda: None,
				),
				"platform_core.conversation": _make_module(
					"platform_core.conversation",
					CONVERSATION_HEADER="Mcp-Conversation-Id",
					session_id=lambda: None,
				),
				"platform_core.ai.oauth": _make_module(
					"platform_core.ai.oauth",
					add_challenge=lambda *_a, **_k: None,
					resource_metadata=lambda: None,
					spend_call=lambda *_a, **_k: None,
				),
				"platform_core.ai.agent_token": _make_module(
					"platform_core.ai.agent_token",
					MCP_PATH="/api/method/platform_core.api.ai.mcp",
					issue=lambda: {},
					spend_call=lambda: True,
				),
			}
		)
		return modules


FAKE_MODULE = "platform_core.tests._cc_p363_fake_specialists"


def _clause_reviewer_declaration(**overrides: object) -> dict[str, object]:
	base: dict[str, object] = {
		"name": "clause_reviewer",
		"description": "Review contract clauses for missing commercial fields.",
		"non_goals": [
			"Does not give legal advice.",
			"Does not calculate taxes or post ledger entries.",
		],
		"connection_type": "mcp",
		"arguments": f"{FAKE_MODULE}.ReviewClauseArguments",
		"output_schema": f"{FAKE_MODULE}.ReviewClauseOutput",
		"kind": "read",
		"roles": [SPECIALIST_ROLE],
		"max_risk_level": "R0",
		"identity_propagation": "agent_token",
		"license": "MIT",
		"version": "1.2.0",
		"data_destination": "https://clause-reviewer.cc-p363.example.test/mcp",
		"timeout_seconds": 15.0,
		"max_cost": "0.05",
		"fallback_specialist": "summary_helper",
		"enabled": True,
		"handler": f"{FAKE_MODULE}.run_clause_reviewer",
	}
	for field_name, field_val in overrides.items():
		if field_val is None and field_name == "_drop_identity":
			continue
		base[field_name] = field_val
	return base


def _summary_helper_declaration(**overrides: object) -> dict[str, object]:
	base: dict[str, object] = {
		"name": "summary_helper",
		"description": "Produce a plain clause summary inside the company site.",
		"non_goals": ["Does not approve or sign contracts."],
		"connection_type": "in_process",
		"arguments": f"{FAKE_MODULE}.ReviewClauseArguments",
		"output_schema": {
			"type": "object",
			"required": ["specialist_used", "verdict", "checked_code"],
			"properties": {
				"specialist_used": {"type": "string"},
				"verdict": {"type": "string"},
				"checked_code": {"type": "string"},
			},
			"additionalProperties": False,
		},
		"kind": "read",
		"roles": [SPECIALIST_ROLE],
		"max_risk_level": "R0",
		"identity_propagation": "session_user",
		"license": "Apache-2.0",
		"version": "2.0.1",
		"data_destination": "site",
		"timeout_seconds": 5.0,
		"max_cost": "0.01",
		"fallback_specialist": None,
		"enabled": True,
		"handler": f"{FAKE_MODULE}.run_summary_helper",
	}
	base.update(overrides)
	return base


class SpecialistRegistryAcceptanceTests(unittest.TestCase):
	"""CC-P363-A, CC-P363-B and CC-P363-C on the isolated `cc-p363` trial site."""

	def test_cc_p363_a_new_fake_specialist_added_only_by_record_is_listed_without_changing_orchestrator(
		self,
	) -> None:
		with CcP363TrialSite() as site:
			site.register_declarations(_summary_helper_declaration())
			orchestrator = site.build_orchestrator()

			initial_names = [entry["name"] for entry in orchestrator.list_specialists()]
			self.assertEqual(initial_names, ["plt_summary_helper"])
			self.assertNotIn("plt_clause_reviewer", site.mcp_tool_names())

			# Add the second fake specialist ONLY by adding its declaration record to `ai_tools`.
			# The same `orchestrator` instance discovers and runs it without any code change.
			site.add_declaration(_clause_reviewer_declaration())

			listed = {entry["name"]: entry for entry in orchestrator.list_specialists()}
			self.assertEqual(sorted(listed), ["plt_clause_reviewer", "plt_summary_helper"])

			reviewer = listed["plt_clause_reviewer"]
			self.assertEqual(
				reviewer["description"],
				"Review contract clauses for missing commercial fields.",
			)
			self.assertEqual(
				reviewer["non_goals"],
				[
					"Does not give legal advice.",
					"Does not calculate taxes or post ledger entries.",
				],
			)
			self.assertEqual(reviewer["connection_type"], "mcp")
			self.assertEqual(
				sorted(reviewer["input_schema"]["properties"]),
				["clause_text", "document_code"],
			)
			self.assertEqual(
				sorted(reviewer["output_schema"]["properties"]),
				["checked_code", "specialist_used", "verdict"],
			)
			self.assertEqual(reviewer["required_roles"], [SPECIALIST_ROLE])
			self.assertEqual(reviewer["max_risk_level"], "R0")
			self.assertEqual(reviewer["identity_propagation"], "agent_token")
			self.assertEqual(reviewer["license"], "MIT")
			self.assertEqual(reviewer["version"], "1.2.0")
			self.assertEqual(
				reviewer["data_destination"],
				"https://clause-reviewer.cc-p363.example.test/mcp",
			)
			self.assertEqual(reviewer["timeout_seconds"], 15.0)
			self.assertEqual(reviewer["max_cost"], "0.05")
			self.assertEqual(reviewer["fallback_specialist"], "plt_summary_helper")
			self.assertIs(reviewer["enabled"], True)
			self.assertIs(reviewer["active"], True)
			self.assertIsNone(reviewer["disabled_reason"])

			# MCP `tools/list` and `tools/call` also expose and execute the new specialist immediately.
			mcp_tools = site.mcp_tools_by_name()
			self.assertIn("plt_clause_reviewer", mcp_tools)
			self.assertEqual(
				mcp_tools["plt_clause_reviewer"]["_meta"]["specialist"]["connection_type"],
				"mcp",
			)
			call_reply = site.mcp_call_tool(
				"plt_clause_reviewer",
				{"document_code": "DOC-363", "clause_text": "Delivery within 5 business days."},
			)
			self.assertFalse(call_reply["isError"], call_reply)
			self.assertEqual(
				call_reply["structuredContent"],
				{
					"specialist_used": "plt_clause_reviewer",
					"verdict": "clear",
					"checked_code": "DOC-363",
				},
			)

	def test_cc_p363_b_switched_off_specialist_is_hidden_from_lists_and_cannot_be_called(self) -> None:
		with CcP363TrialSite() as site:
			site.register_declarations(_clause_reviewer_declaration(), _summary_helper_declaration())
			orchestrator = site.build_orchestrator()

			toggled = orchestrator.set_specialist_enabled("plt_clause_reviewer", False)
			self.assertIs(toggled["enabled"], False)
			self.assertIs(toggled["active"], False)
			self.assertEqual(toggled["disabled_code"], "specialist_disabled")
			self.assertTrue(toggled["disabled_reason"])

			# Hidden from orchestrator active list, MCP `tools/list` and module manifest tool references.
			self.assertEqual(
				[entry["name"] for entry in orchestrator.list_specialists()],
				["plt_summary_helper"],
			)
			self.assertNotIn("plt_clause_reviewer", site.mcp_tool_names())
			self.assertEqual(
				site.registry.app_tool_references(),
				{"platform_core": [{"name": "plt_summary_helper"}]},
			)

			# Calling through MCP `tools/call` is refused and never invokes the specialist backend.
			mcp_denied = site.mcp_call_tool(
				"plt_clause_reviewer",
				{"document_code": "DOC-363", "clause_text": "Payment net 30."},
			)
			self.assertTrue(mcp_denied["isError"])
			self.assertEqual(mcp_denied["structuredContent"]["error"]["code"], "specialist_disabled")
			self.assertEqual(site.runtime.calls, [])
			self.assertEqual(site.action_logs[-1]["deny_reason"], "specialist_disabled")

			# Calling directly through the orchestrator is also refused.
			with self.assertRaises(site.mcp.ToolDenied) as caught:
				orchestrator.delegate(
					"plt_clause_reviewer",
					{"document_code": "DOC-363", "clause_text": "Payment net 30."},
				)
			self.assertEqual(caught.exception.code, "specialist_disabled")
			self.assertEqual(site.runtime.calls, [])

			# Switching back on restores visibility and execution.
			orchestrator.set_specialist_enabled("plt_clause_reviewer", True)
			self.assertIn("plt_clause_reviewer", site.mcp_tool_names())
			reopened_reply = orchestrator.delegate(
				"plt_clause_reviewer",
				{"document_code": "DOC-363", "clause_text": "Payment net 30."},
			)
			self.assertEqual(reopened_reply["verdict"], "clear")

	def test_cc_p363_c_specialist_without_identity_propagation_is_accepted_stays_closed_and_writes_reason(
		self,
	) -> None:
		without_identity = _clause_reviewer_declaration()
		del without_identity["identity_propagation"]

		with CcP363TrialSite() as site:
			site.sign_in(MEMBER_EMAIL, language="tr")
			site.register_declarations(without_identity, _summary_helper_declaration())
			orchestrator = site.build_orchestrator()

			# Registration is accepted without logging a load error.
			self.assertEqual(site.logged_errors, [])
			stored = orchestrator.get_specialist("plt_clause_reviewer")
			if stored is None:
				self.fail("Expected plt_clause_reviewer to be stored in the registry.")
			self.assertIs(stored["active"], False)
			self.assertIsNone(stored["identity_propagation"])
			self.assertEqual(stored["disabled_code"], "identity_propagation_missing")
			self.assertIn("kimlik", stored["disabled_reason"].lower())

			# Even if the switch is explicitly set to True, missing identity propagation keeps it closed.
			after_switch_on = orchestrator.set_specialist_enabled("plt_clause_reviewer", True)
			self.assertIs(after_switch_on["active"], False)
			self.assertEqual(after_switch_on["disabled_code"], "identity_propagation_missing")

			# Absent from active lists, present in inactive inspection, and uncallable.
			self.assertEqual(
				[entry["name"] for entry in orchestrator.list_specialists()],
				["plt_summary_helper"],
			)
			all_registered = {
				entry["name"]: entry for entry in orchestrator.list_specialists(include_inactive=True)
			}
			self.assertIn("plt_clause_reviewer", all_registered)
			self.assertIs(all_registered["plt_clause_reviewer"]["active"], False)
			self.assertNotIn("plt_clause_reviewer", site.mcp_tool_names())

			denied = site.mcp_call_tool(
				"plt_clause_reviewer",
				{"document_code": "DOC-363", "clause_text": "Confidentiality clause."},
			)
			self.assertTrue(denied["isError"])
			self.assertEqual(
				denied["structuredContent"]["error"]["code"],
				"identity_propagation_missing",
			)
			self.assertEqual(site.runtime.calls, [])

	def test_external_specialist_that_cannot_carry_user_identity_stays_closed(self) -> None:
		non_user_mode = _clause_reviewer_declaration(identity_propagation="service_account")
		local_session_on_remote = _clause_reviewer_declaration(
			name="remote_with_local_session",
			connection_type="http",
			identity_propagation="session_user",
		)

		with CcP363TrialSite() as site:
			site.register_declarations(non_user_mode, local_session_on_remote, _summary_helper_declaration())
			orchestrator = site.build_orchestrator()

			for closed_name in ("plt_clause_reviewer", "plt_remote_with_local_session"):
				record = orchestrator.get_specialist(closed_name)
				if record is None:
					self.fail(f"Expected {closed_name} to be stored in the registry.")
				self.assertIs(record["active"], False)
				self.assertEqual(record["disabled_code"], "identity_not_propagated")
				self.assertTrue(record["disabled_reason"])
				self.assertNotIn(closed_name, site.mcp_tool_names())

	def test_role_and_site_isolation_and_agpl_core_guard(self) -> None:
		with CcP363TrialSite(TRIAL_SITE_NAME) as site_one:
			site_one.register_declarations(_clause_reviewer_declaration(), _summary_helper_declaration())
			orchestrator_one = site_one.build_orchestrator()
			orchestrator_one.set_specialist_enabled("plt_clause_reviewer", False)

			# A user without `Accounts User` sees neither specialist and cannot call the open one.
			site_one.sign_in(RESTRICTED_EMAIL)
			self.assertEqual(orchestrator_one.list_specialists(), [])
			denied = site_one.mcp_call_tool(
				"plt_summary_helper",
				{"document_code": "DOC-363", "clause_text": "Scope clause."},
			)
			self.assertTrue(denied["isError"])
			self.assertEqual(denied["structuredContent"]["error"]["code"], "role_required")
			self.assertEqual(site_one.runtime.calls, [])

			# In-process AGPL-3.0 code inside `platform_core` is rejected by `build_app_tool` (O-12).
			agpl_in_core = _summary_helper_declaration(name="agpl_embedded", license="AGPL-3.0")
			with self.assertRaises(ValueError):
				site_one.registry.build_app_tool("platform_core", agpl_in_core, set())

		# Another company's isolated site keeps its own specialist switch state.
		with CcP363TrialSite(OTHER_SITE_NAME) as site_two:
			site_two.register_declarations(_clause_reviewer_declaration(), _summary_helper_declaration())
			orchestrator_two = site_two.build_orchestrator()
			self.assertIn(
				"plt_clause_reviewer",
				[entry["name"] for entry in orchestrator_two.list_specialists()],
			)

	def test_timeout_cost_limit_output_validation_and_fallback_specialist(self) -> None:
		with CcP363TrialSite() as site:
			site.register_declarations(_clause_reviewer_declaration(), _summary_helper_declaration())
			orchestrator = site.build_orchestrator()

			# 1. Primary specialist times out -> active fallback specialist (`plt_summary_helper`) answers.
			site.runtime.raise_timeout_for.add("clause_reviewer")
			fallback_reply = site.mcp_call_tool(
				"plt_clause_reviewer",
				{"document_code": "DOC-363", "clause_text": "Fallback on timeout."},
			)
			self.assertFalse(fallback_reply["isError"], fallback_reply)
			self.assertEqual(fallback_reply["structuredContent"]["specialist_used"], "plt_summary_helper")
			site.runtime.raise_timeout_for.clear()

			# 2. Primary specialist exceeds `max_cost` ("0.05") -> fallback specialist answers.
			site.runtime.cost_by_specialist["clause_reviewer"] = "0.12"
			cost_fallback = orchestrator.delegate(
				"plt_clause_reviewer",
				{"document_code": "DOC-364", "clause_text": "Fallback on cost ceiling."},
			)
			self.assertEqual(cost_fallback["specialist_used"], "plt_summary_helper")

			# 3. If fallback specialist is switched off, cost excess is denied with `specialist_cost_limit`.
			orchestrator.set_specialist_enabled("plt_summary_helper", False)
			cost_denied = site.mcp_call_tool(
				"plt_clause_reviewer",
				{"document_code": "DOC-365", "clause_text": "No active fallback."},
			)
			self.assertTrue(cost_denied["isError"])
			self.assertEqual(cost_denied["structuredContent"]["error"]["code"], "specialist_cost_limit")
			site.runtime.cost_by_specialist.clear()

			# 4. Output violating declared `output_schema` is denied with `invalid_specialist_output`.
			site.runtime.override_output_by_specialist["clause_reviewer"] = {"unexpected_key": 123}
			invalid_output = site.mcp_call_tool(
				"plt_clause_reviewer",
				{"document_code": "DOC-366", "clause_text": "Broken output shape."},
			)
			self.assertTrue(invalid_output["isError"])
			self.assertEqual(
				invalid_output["structuredContent"]["error"]["code"],
				"invalid_specialist_output",
			)


if __name__ == "__main__":
	unittest.main()
