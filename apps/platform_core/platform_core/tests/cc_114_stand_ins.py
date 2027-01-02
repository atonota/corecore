# SPDX-License-Identifier: MIT
"""CC-114: bench-free framework boundary stand-ins and product module loader."""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import inspect
import json
import sys
import types
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
FIXED_INSTANT = datetime(2026, 12, 25, 7, 45, tzinfo=UTC)


def _make_module(mod_name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(mod_name)
	created.__spec__ = importlib.machinery.ModuleSpec(mod_name, None)
	created.__dict__.update(attributes)
	return created


def _pydantic_stand_in() -> types.ModuleType:
	"""Minimal BaseModel and Field stand-in when pydantic is not installed locally."""
	sentinel = object()

	class StandInValidationError(ValueError):
		pass

	def field_spec(default=sentinel, **constraints):
		return SimpleNamespace(default=default, constraints=constraints)

	class StandInBaseModel:
		def __init_subclass__(cls, **kwargs):
			super().__init_subclass__(**kwargs)
			declared = {}
			defaults = {}
			for base in reversed(cls.__mro__[1:]):
				declared.update(getattr(base, "_declared_fields", {}))
				defaults.update(getattr(base, "_field_defaults", {}))
			own_annotations = inspect.get_annotations(cls, eval_str=False)
			for key in own_annotations:
				declared[key] = own_annotations[key]
				raw_default = cls.__dict__.get(key, sentinel)
				if isinstance(raw_default, SimpleNamespace) and hasattr(raw_default, "constraints"):
					if raw_default.default is not sentinel:
						defaults[key] = raw_default.default
				elif raw_default is not sentinel:
					defaults[key] = raw_default
			cls._declared_fields = declared
			cls._field_defaults = defaults

		def __init__(self, **entries):
			self._entries = dict(entries)
			for key, entry in entries.items():
				setattr(self, key, entry)

		@classmethod
		def model_json_schema(cls, schema_generator=None) -> dict:
			required = [key for key in cls._declared_fields if key not in cls._field_defaults]
			built_schema = {
				"type": "object",
				"properties": {key: {} for key in cls._declared_fields},
			}
			if required:
				built_schema["required"] = required
			return built_schema

		@classmethod
		def model_validate(cls, payload) -> StandInBaseModel:
			if not isinstance(payload, dict):
				raise StandInValidationError("Arguments must be a JSON object.")
			unknown = set(payload) - set(cls._declared_fields)
			if unknown:
				raise StandInValidationError(f"Extra inputs are not permitted: {sorted(unknown)}")
			resolved = {}
			for key in cls._declared_fields:
				if key in payload:
					resolved[key] = payload[key]
				elif key in cls._field_defaults:
					resolved[key] = cls._field_defaults[key]
				else:
					raise StandInValidationError(f"Missing required argument: {key}")
			return cls(**resolved)

		def model_dump(self) -> dict:
			return dict(self._entries)

	return _make_module(
		"pydantic",
		BaseModel=StandInBaseModel,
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
	root = _make_module("werkzeug", wrappers=wrappers)
	return {"werkzeug": root, "werkzeug.wrappers": wrappers}


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Framework boundary modules required to import the product layers without a bench."""
	modules: dict[str, types.ModuleType] = {}
	if importlib.util.find_spec("pydantic") is not None:
		pydantic_mod = importlib.import_module("pydantic")
	else:
		pydantic_mod = _pydantic_stand_in()
		modules["pydantic"] = pydantic_mod

	if importlib.util.find_spec("werkzeug") is not None:
		response_cls = importlib.import_module("werkzeug.wrappers").Response
	else:
		modules.update(_werkzeug_stand_ins())
		response_cls = modules["werkzeug.wrappers"].Response

	if importlib.util.find_spec("redis") is None:
		class StandInRedisError(Exception):
			pass

		redis_exceptions = _make_module(
			"redis.exceptions",
			RedisError=StandInRedisError,
			ConnectionError=StandInRedisError,
			TimeoutError=StandInRedisError,
		)
		modules["redis"] = _make_module("redis", exceptions=redis_exceptions)
		modules["redis.exceptions"] = redis_exceptions

	def passthrough_decorator(*_args, **_kwargs):
		return lambda fn: fn

	class McpError(Exception):
		def __init__(self, code: int, message: str, status: int = 400):
			super().__init__(message)
			self.code = code
			self.status = status

	class ToolArguments(pydantic_mod.BaseModel):
		pass

	protocol = _make_module(
		"frappe.mcp.protocol",
		INVALID_REQUEST=-32600,
		INVALID_PARAMS=-32602,
		METHOD_NOT_FOUND=-32601,
		LEGACY_VERSION="2025-03-26",
		LATEST_VERSION="2025-06-18",
		SUPPORTED_VERSIONS=("2025-03-26", "2025-06-18"),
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
		request_version=lambda request, params: "2025-06-18",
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

	no_value_fields = frozenset(
		{
			"Section Break",
			"Column Break",
			"Tab Break",
			"HTML",
			"Table",
			"Table MultiSelect",
			"Button",
			"Image",
			"Fold",
			"Heading",
		}
	)
	frappe_document = _make_module("frappe.model.document", Document=object)
	frappe_model = _make_module(
		"frappe.model",
		NO_VALUE_FIELDS=no_value_fields,
		table_fields=("Table", "Table MultiSelect"),
		document=frappe_document,
	)
	frappe_model.__path__ = []
	frappe_response = _make_module("frappe.utils.response", json_handler=str)
	frappe_password = _make_module("frappe.utils.password", get_encryption_key=None)
	frappe_utils = _make_module(
		"frappe.utils",
		add_days=lambda dt, days: dt,
		add_to_date=lambda dt, **_kw: dt or FIXED_INSTANT.replace(tzinfo=None),
		get_datetime=lambda dt=None: dt if isinstance(dt, datetime) else FIXED_INSTANT.replace(tzinfo=None),
		get_fullname=lambda user=None: "CC114 Tester",
		get_host_name=lambda: "cc114.localhost",
		get_system_timezone=lambda: "Europe/Istanbul",
		now_datetime=lambda: FIXED_INSTANT.replace(tzinfo=None),
		strip_html=lambda text: str(text),
		response=frappe_response,
		password=frappe_password,
	)
	frappe_utils.__path__ = []
	frappe_perm_page = _make_module(
		"frappe.core.page.permission_manager",
		permission_manager=SimpleNamespace(),
	)
	frappe_desk_report = _make_module(
		"frappe.desk.query_report",
		run=lambda **_kw: {"columns": [], "result": []},
	)

	class ValidationFailureError(ValueError):
		pass

	class MissingRecordError(LookupError):
		pass

	def raise_frappe_error(message, exc=ValidationFailureError):
		raise exc(message)

	frappe_root = _make_module(
		"frappe",
		_=lambda text, context=None, **_kw: text,
		whitelist=passthrough_decorator,
		PermissionError=PermissionError,
		ValidationError=ValidationFailureError,
		DoesNotExistError=MissingRecordError,
		conf={},
		local=SimpleNamespace(site="cc114.localhost", module_app={}),
		session=SimpleNamespace(user="Guest", data={}),
		request=None,
		db=SimpleNamespace(
			transaction_writes=0,
			commit=lambda: None,
			rollback=lambda: None,
		),
		clear_messages=lambda: None,
		get_hooks=lambda *_args, **_kwargs: [],
		get_installed_apps=lambda: [],
		get_request_header=lambda *_args, **_kwargs: None,
		get_roles=lambda *_args, **_kwargs: [],
		has_permission=lambda *_args, **_kwargs: False,
		log_error=lambda **_kwargs: None,
		logger=lambda *_args, **_kwargs: SimpleNamespace(warning=lambda *_a, **_k: None),
		only_for=lambda *_args, **_kwargs: None,
		scrub=lambda text: str(text).strip().lower().replace(" ", "_").replace("-", "_"),
		throw=raise_frappe_error,
	)

	api_pkg = _make_module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]

	modules.update(
		{
			"platform_core.api": api_pkg,
			"frappe": frappe_root,
			"frappe.permissions": _make_module(
				"frappe.permissions",
				has_permission=lambda *_args, **_kwargs: True,
				is_system_user=lambda *_args, **_kwargs: True,
			),
			"frappe.rate_limiter": _make_module("frappe.rate_limiter", rate_limit=passthrough_decorator),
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
			"frappe.core.page.permission_manager": frappe_perm_page,
			"frappe.desk": _make_module("frappe.desk"),
			"frappe.desk.query_report": frappe_desk_report,
			"platform_core.identity": _make_module("platform_core.identity"),
			"platform_core.identity.api": _make_module(
				"platform_core.identity.api",
				mcp_oauth_config=lambda: None,
				may_process_personal_data=lambda *_args, **_kwargs: True,
			),
			"platform_core.identity.step_up": _make_module(
				"platform_core.identity.step_up", require=lambda *_args, **_kwargs: None
			),
			"platform_core.model_gateway": _make_module("platform_core.model_gateway"),
			"platform_core.model_gateway.api": _make_module(
				"platform_core.model_gateway.api", require_enabled=lambda: None
			),
			"platform_core.shell.api": _make_module(
				"platform_core.shell.api",
				parents_showing_table=lambda *_a, **_k: importlib.import_module(
					"platform_core.shell.metadata"
				).parents_showing_table(*_a, **_k),
				user_secret_fieldnames=lambda *_a, **_k: importlib.import_module(
					"platform_core.shell.metadata"
				).user_secret_fieldnames(*_a, **_k),
				user_shown_fieldnames=lambda *_a, **_k: importlib.import_module(
					"platform_core.shell.metadata"
				).user_shown_fieldnames(*_a, **_k),
			),
			"platform_core.conversation": _make_module(
				"platform_core.conversation",
				CONVERSATION_HEADER="Mcp-Conversation-Id",
				session_id=lambda: None,
			),
			"platform_core.ai.oauth": _make_module(
				"platform_core.ai.oauth",
				add_challenge=lambda *_args, **_kwargs: None,
				resource_metadata=lambda: None,
				spend_call=lambda *_args, **_kwargs: None,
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


def _load_product_modules():
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	if not REAL_FRAPPE:
		built_stand_ins = _stand_ins()
		for pre_mod in (
			"pydantic",
			"werkzeug",
			"werkzeug.wrappers",
			"redis",
			"redis.exceptions",
			"frappe.utils",
			"frappe.utils.response",
			"frappe.utils.password",
			"platform_core.identity.api",
		):
			if pre_mod in built_stand_ins:
				sys.modules.setdefault(pre_mod, built_stand_ins[pre_mod])
		# Load test_cc_107 before inserting the stand-in frappe module so REAL_FRAPPE stays accurate.
		importlib.import_module("platform_core.tests.test_cc_107")
		for mod_name, mod_entry in built_stand_ins.items():
			sys.modules.setdefault(mod_name, mod_entry)
	return (
		importlib.import_module("frappe"),
		importlib.import_module("platform_core.api.ai"),
		importlib.import_module("platform_core.ai.fields"),
		importlib.import_module("platform_core.ai.store"),
		importlib.import_module("platform_core.ai.proposals"),
		importlib.import_module("platform_core.sdk"),
		importlib.import_module("platform_core.sdk.genui"),
	)


frappe_mod, ai_api, field_rules, ai_store, ai_proposals, sdk_mod, genui_mod = _load_product_modules()
