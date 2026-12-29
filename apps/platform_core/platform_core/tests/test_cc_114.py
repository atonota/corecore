# SPDX-License-Identifier: MIT
"""CC-114: constrain Select field AI suggestions and write proposals to the defined option list.

Each case runs in its own isolated cc-114 sandbox (distinct site, user, DocType, option codes,
records, configuration and logs). The permitted "open" code case (CC-114-A) and the invented
option code case (CC-114-B) share no state and are exercised through the product entry points
`platform_core.sdk` and `platform_core.api.ai.mcp`.
"""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import inspect
import json
import sys
import types
import typing
import unittest
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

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

		redis_exceptions = _make_module("redis.exceptions", RedisError=StandInRedisError)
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
	)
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
			"frappe.rate_limiter": _make_module("frappe.rate_limiter", rate_limit=passthrough_decorator),
			"frappe.mcp": mcp_pkg,
			"frappe.mcp.protocol": protocol,
			"frappe.mcp.transport": transport,
			"frappe.mcp.tools": mcp_tools,
			"frappe.model": frappe_model,
			"frappe.model.document": frappe_document,
			"frappe.utils": frappe_utils,
			"frappe.utils.response": frappe_response,
			"frappe.core": _make_module("frappe.core"),
			"frappe.core.page": _make_module("frappe.core.page"),
			"frappe.core.page.permission_manager": frappe_perm_page,
			"frappe.desk": _make_module("frappe.desk"),
			"frappe.desk.query_report": frappe_desk_report,
			"platform_core.identity": _make_module("platform_core.identity"),
			"platform_core.identity.api": _make_module(
				"platform_core.identity.api", mcp_oauth_config=lambda: None
			),
			"platform_core.identity.step_up": _make_module(
				"platform_core.identity.step_up", require=lambda *_args, **_kwargs: None
			),
			"platform_core.model_gateway": _make_module("platform_core.model_gateway"),
			"platform_core.model_gateway.api": _make_module(
				"platform_core.model_gateway.api", require_enabled=lambda: None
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
		for pre_mod in ("pydantic", "werkzeug", "werkzeug.wrappers", "redis", "redis.exceptions"):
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

LABEL_OPEN = "A\u00e7\u0131k"
LABEL_CLOSED = "Kapal\u0131"
LABEL_DRAFT = "Taslak"
LABEL_PUBLISHED = "Yay\u0131nda"


class FakeField(SimpleNamespace):
	def __init__(
		self,
		fieldname: str,
		fieldtype: str,
		*,
		label: str | None = None,
		description: str = "Field description.",
		options: str | None = None,
		reqd: int = 0,
		read_only: int = 0,
		hidden: int = 0,
		permlevel: int = 0,
	):
		super().__init__(
			fieldname=fieldname,
			fieldtype=fieldtype,
			label=label or fieldname.replace("_", " ").title(),
			description=description,
			options=options,
			reqd=reqd,
			read_only=read_only,
			hidden=hidden,
			permlevel=permlevel,
		)


class FakeMeta:
	"""Isolated DocType metadata double for a single cc-114 arena."""

	def __init__(
		self,
		doctype_name: str,
		fields: list[FakeField],
		*,
		module: str = "CC114 Sandbox",
		readable_levels: tuple[int, ...] = (0,),
		writable_levels: tuple[int, ...] = (0,),
		istable: bool = False,
	):
		self.name = doctype_name
		self.module = module
		self.description = f"Sandbox definition for {doctype_name}."
		self.custom = False
		self.istable = istable
		self.issingle = False
		self.is_submittable = False
		self.autoname = "hash"
		self.title_field = fields[0].fieldname if fields else None
		self.fields = list(fields)
		self._readable_levels = set(readable_levels)
		self._writable_levels = set(writable_levels)

	def get_field(self, fieldname: str) -> FakeField | None:
		return next((entry for entry in self.fields if entry.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type: str = "read", **_options) -> list[str]:
		allowed_levels = self._readable_levels if permission_type == "read" else self._writable_levels
		return [
			entry.fieldname
			for entry in self.fields
			if entry.fieldtype not in ("Table", "Table MultiSelect")
			and (entry.permlevel or 0) in allowed_levels
		]

	def get_permlevel_access(self, permission_type: str = "read", **_options) -> list[int]:
		return sorted(self._readable_levels if permission_type == "read" else self._writable_levels)

	def get_table_fields(self) -> list[FakeField]:
		return [entry for entry in self.fields if entry.fieldtype in ("Table", "Table MultiSelect")]


class FakeDocument:
	"""Stored record double inside one cc-114 sandbox."""

	def __init__(self, doctype: str, fields_map: dict[str, typing.Any]):
		self.doctype = doctype
		self._fields_map = dict(fields_map)
		self.name = str(fields_map["name"])
		self.modified = str(fields_map.get("modified", "2026-12-25 07:45:00"))
		self.docstatus = int(fields_map.get("docstatus", 0))
		self.saved = False

	def get(self, key: str, default=None):
		return self._fields_map.get(key, default)

	def update(self, changes_map: dict[str, typing.Any]) -> None:
		self._fields_map.update(changes_map)

	def check_permission(self, permission_type: str = "read") -> None:
		return None

	def apply_fieldlevel_read_permissions(self) -> None:
		return None

	def as_dict(self) -> dict[str, typing.Any]:
		return {
			"doctype": self.doctype,
			"modified": self.modified,
			"docstatus": self.docstatus,
			**self._fields_map,
		}

	def save(self, *_args, **_kwargs) -> None:
		self.saved = True


class FixedOptionSuggester:
	"""Local stand-in for the model gateway. Records outbound calls and answers with one code."""

	def __init__(self, suggested_code: typing.Any, *, configured: bool = True):
		self.suggested_code = suggested_code
		self.configured = configured
		self.calls: list[dict[str, typing.Any]] = []

	def is_configured(self) -> bool:
		return self.configured

	def suggest(
		self,
		doctype: str,
		fieldname: str,
		option_codes: tuple[str, ...],
		hint: str = "",
	) -> typing.Any:
		self.calls.append(
			{
				"doctype": doctype,
				"fieldname": fieldname,
				"option_codes": option_codes,
				"hint": hint,
			}
		)
		return self.suggested_code


class CC114Sandbox:
	"""Isolated cc-114 test arena: owns its site, user, DocTypes, translations, records and logs."""

	def __init__(
		self,
		*,
		site: str,
		user: str,
		meta: FakeMeta,
		translations: dict[tuple[str, str | None], str] | None = None,
		records: list[dict[str, typing.Any]] | None = None,
		site_config: dict[str, typing.Any] | None = None,
		extra_metas: tuple[FakeMeta, ...] = (),
		can_read: bool = True,
		can_write: bool = True,
	):
		self.site = site
		self.user = user
		self.meta = meta
		self.metas = {entry.name: entry for entry in (meta, *extra_metas)}
		self.translations = dict(translations or {})
		self.site_config = dict(site_config or {})
		self.can_read = can_read
		self.can_write = can_write
		self.action_logs: list[dict[str, typing.Any]] = []
		self.error_logs: list[dict[str, typing.Any]] = []
		self.warning_logs: list[str] = []
		self.proposals: dict[str, SimpleNamespace] = {}
		self.documents: dict[str, FakeDocument] = {
			str(row["name"]): FakeDocument(meta.name, row) for row in (records or [])
		}

	def translate(self, text: str, context: str | None = None, **_options) -> str:
		if (text, context) in self.translations:
			return self.translations[(text, context)]
		if (text, None) in self.translations:
			return self.translations[(text, None)]
		return text

	def enter(self, stack: ExitStack, *, rpc_body: str | None = None) -> None:
		fake_local = SimpleNamespace(
			site=self.site,
			conf={**self.site_config, "db_name": self.site},
			module_app={frappe_mod.scrub(self.meta.module): "cc114_sample"},
			request_ip="127.0.0.1",
			mcp_oauth=None,
			yz_agent=None,
			yz_client_info=None,
		)
		fake_session = SimpleNamespace(user=self.user, data={})
		fake_db = SimpleNamespace(
			transaction_writes=0,
			commit=lambda: None,
			rollback=lambda: None,
		)

		def get_meta(doctype: str) -> FakeMeta:
			if doctype in self.metas:
				return self.metas[doctype]
			raise frappe_mod.DoesNotExistError(doctype)

		def get_doc(doctype: str, record_name: str, for_update: bool = False) -> FakeDocument:
			if doctype == self.meta.name and record_name in self.documents:
				return self.documents[record_name]
			raise frappe_mod.DoesNotExistError(record_name)

		def has_permission(doctype: str, ptype: str = "read", doc=None, user=None, **_kwargs) -> bool:
			if ptype == "read":
				return self.can_read
			if ptype in ("write", "create"):
				return self.can_write
			return False

		def insert_log(entry: dict[str, typing.Any]) -> str:
			log_id = f"LOG-{len(self.action_logs) + 1}"
			self.action_logs.append({"name": log_id, **entry})
			return log_id

		def record_error(**details) -> None:
			self.error_logs.append(dict(details))

		def make_logger(*_args, **_kwargs):
			return SimpleNamespace(warning=lambda message, *_a, **_k: self.warning_logs.append(str(message)))

		def open_proposal(tool, validated_args: dict[str, typing.Any]):
			preview_spec = tool.preview(**validated_args)
			proposal_id = f"PROP-{len(self.proposals) + 1}"
			proposal_doc = SimpleNamespace(
				name=proposal_id,
				status="pending",
				target_doctype=preview_spec.get("target_doctype"),
				target_name=preview_spec.get("target_name"),
			)
			self.proposals[proposal_id] = proposal_doc
			preview_body = {
				"action": preview_spec["action"],
				"summary": preview_spec["summary"],
				"changes": preview_spec["changes"],
			}
			if preview_spec.get("details") is not None:
				preview_body["details"] = preview_spec["details"]
			envelope = {
				"status": "approval_required",
				"proposal_id": proposal_id,
				"risk_level": "R2",
				"preview": preview_body,
				"expires_at": "2026-12-25T10:55:00+03:00",
				"created_at": "2026-12-25T10:45:00+03:00",
			}
			return envelope, proposal_doc

		counters: dict[str, int] = {}

		def increment(cache_key: str, amount: int) -> int:
			counters[cache_key] = counters.get(cache_key, 0) + amount
			return counters[cache_key]

		test_cache = SimpleNamespace(
			make_key=lambda key: key.encode(),
			get=counters.get,
			setex=lambda key, _seconds, count: counters.update({key: count}),
			incrby=increment,
		)
		if rpc_body is not None:
			fake_request = SimpleNamespace(
				method="POST",
				path="/api/method/platform_core.api.ai.mcp",
				is_json=True,
				accept_mimetypes={"application/json": True},
				body=rpc_body,
				get_data=lambda: rpc_body,
				headers={"Content-Type": "application/json", "Accept": "application/json"},
			)
			stack.enter_context(patch.object(frappe_mod, "request", fake_request, create=True))

		patches = (
			patch.object(frappe_mod, "cache", test_cache, create=True),
			patch.object(frappe_mod, "_", self.translate, create=True),
			patch("platform_core.ai.fields._", self.translate),
			patch("platform_core.ai.tools.write._", self.translate),
			patch("platform_core.ai.mcp._", self.translate),
			patch.object(frappe_mod, "local", fake_local, create=True),
			patch.object(frappe_mod, "session", fake_session, create=True),
			patch.object(frappe_mod, "conf", self.site_config, create=True),
			patch.object(frappe_mod, "db", fake_db, create=True),
			patch.object(frappe_mod, "get_meta", get_meta, create=True),
			patch.object(frappe_mod, "get_doc", get_doc, create=True),
			patch.object(frappe_mod, "has_permission", has_permission, create=True),
			patch.object(frappe_mod, "get_installed_apps", lambda: [], create=True),
			patch.object(frappe_mod, "get_roles", lambda *_a, **_k: ["CC114 Member"], create=True),
			patch.object(frappe_mod, "get_hooks", lambda *_a, **_k: [], create=True),
			patch.object(frappe_mod, "get_request_header", lambda *_a, **_k: None, create=True),
			patch.object(frappe_mod, "clear_messages", lambda: None, create=True),
			# The sandbox member is a desk user. The shell metadata reads the user type (CC-P718).
			patch("platform_core.shell.metadata.is_system_user", lambda *_a, **_k: True),
			patch.object(frappe_mod, "log_error", record_error, create=True),
			patch.object(frappe_mod, "logger", make_logger, create=True),
			patch.object(ai_store, "insert_log", insert_log, create=True),
			patch.object(ai_proposals, "open_proposal", open_proposal),
			patch.multiple(
				"platform_core.ai.timestamps",
				now_datetime=lambda: FIXED_INSTANT.replace(tzinfo=None),
				get_system_timezone=lambda: "UTC",
			),
			patch("platform_core.ai.mcp.require_enabled", lambda: None),
			patch("platform_core.ai.mcp.agent_token.spend_call", lambda: True),
		)
		for test_patch in patches:
			stack.enter_context(test_patch)

	def run_in_site(self, action):
		with ExitStack() as stack:
			self.enter(stack)
			return action()

	def call_mcp_tool(self, tool_name: str, arguments: dict[str, typing.Any]) -> dict[str, typing.Any]:
		rpc_body = json.dumps(
			{
				"jsonrpc": "2.0",
				"id": 1,
				"method": "tools/call",
				"params": {"name": tool_name, "arguments": arguments},
			}
		)
		with ExitStack() as stack:
			self.enter(stack, rpc_body=rpc_body)
			http_response = ai_api.mcp()
		if http_response.status_code != 200:
			raise AssertionError(f"Unexpected HTTP status {http_response.status_code}")
		return http_response.json["result"]


class TestCC114PermittedOpenCode(unittest.TestCase):
	"""CC-114-A: a permitted 'open' option code is accepted and shown with its own localized label."""

	DOCTYPE = "CC114 Permitted Select Sample"
	RECORD = "CC114-A-001"
	VERSION = "2026-12-25 07:30:00"
	RAW_NOTE_MARKER = "CC114-A-PRIVATE-NOTE-4410"

	def _build_sandbox(self) -> CC114Sandbox:
		meta = FakeMeta(
			self.DOCTYPE,
			[
				FakeField("summary", "Data", label="Summary", description="Short summary."),
				FakeField(
					"ticket_state",
					"Select",
					label="Ticket State",
					description="Current workflow option.",
					options="open\nclosed",
				),
			],
		)
		return CC114Sandbox(
			site="cc114-a.localhost",
			user="cc114-a@example.test",
			meta=meta,
			translations={
				("open", self.DOCTYPE): LABEL_OPEN,
				("closed", self.DOCTYPE): LABEL_CLOSED,
			},
			records=[
				{
					"name": self.RECORD,
					"modified": self.VERSION,
					"summary": self.RAW_NOTE_MARKER,
					"ticket_state": "closed",
				}
			],
			site_config={"sdk_ai_fields": {self.DOCTYPE: ["ticket_state"]}},
		)

	def test_cc_114_a_permitted_open_code_is_shown_with_its_own_label(self):
		sandbox = self._build_sandbox()
		record = sandbox.documents[self.RECORD]
		suggester = FixedOptionSuggester("open")
		service = field_rules.SelectOptionService(
			field_rules.SelectOptionCatalog(),
			field_rules.field_policy_service(),
			suggester,
		)

		expected_choices = [
			{"value": "open", "label": LABEL_OPEN},
			{"value": "closed", "label": LABEL_CLOSED},
		]

		nodes = sandbox.run_in_site(lambda: sdk_mod.schema(record))
		by_field = {node["field"]: node for node in nodes}
		self.assertEqual(by_field["ticket_state"]["mode"], "suggest")
		self.assertEqual(by_field["ticket_state"]["choices"], expected_choices)

		genui_controls = sandbox.run_in_site(
			lambda: genui_mod.components(record, [{"field": "ticket_state", "type": "select"}])
		)
		self.assertEqual(
			genui_controls,
			[
				{
					"field": "ticket_state",
					"type": "select",
					"editable": True,
					"mode": "suggest",
					"choices": expected_choices,
				}
			],
		)

		suggested_preview = sandbox.run_in_site(
			lambda: sdk_mod.suggest_option(record, "ticket_state", self.VERSION, service=service)
		)
		self.assertEqual(
			suggested_preview,
			{
				"type": "option-preview",
				"field": "ticket_state",
				"option": "open",
				"label": LABEL_OPEN,
				"choices": expected_choices,
				"version": self.VERSION,
			},
		)
		self.assertEqual(len(suggester.calls), 1)
		self.assertEqual(suggester.calls[0]["option_codes"], ("open", "closed"))

		direct_preview = sandbox.run_in_site(
			lambda: sdk_mod.preview(record, {"field": "ticket_state", "option": "open"}, self.VERSION)
		)
		self.assertEqual(direct_preview, suggested_preview)

		proposal_reply = sandbox.call_mcp_tool(
			"plt_update_document",
			{"doctype": self.DOCTYPE, "name": self.RECORD, "data": {"ticket_state": "open"}},
		)
		self.assertFalse(proposal_reply["isError"], proposal_reply)
		proposal_body = proposal_reply["structuredContent"]
		self.assertEqual(proposal_body["status"], "approval_required")
		self.assertEqual(
			proposal_body["preview"]["changes"],
			[{"fieldname": "ticket_state", "label": "Ticket State", "old": "closed", "new": "open"}],
		)
		self.assertEqual(
			proposal_body["preview"]["details"]["options"]["ticket_state"],
			{"code": "open", "label": LABEL_OPEN},
		)

		# Out-of-scope guardrails: the suggestion never mutates the record and logs carry no raw text.
		self.assertFalse(record.saved)
		self.assertEqual(record.get("ticket_state"), "closed")
		serialized_logs = json.dumps([sandbox.action_logs, sandbox.error_logs, sandbox.warning_logs])
		self.assertNotIn(self.RAW_NOTE_MARKER, serialized_logs)


class TestCC114InventedOptionCode(unittest.TestCase):
	"""CC-114-B: an invented option code is refused and adds no new option to the defined list."""

	DOCTYPE = "CC114 Invented Select Sample"
	CHILD_DOCTYPE = "CC114 Invented Child Row"
	RECORD = "CC114-B-001"
	VERSION = "2026-12-25 07:40:00"
	INVENTED_CODE = "invented_stage_9941"

	def _build_sandbox(self) -> CC114Sandbox:
		child_meta = FakeMeta(
			self.CHILD_DOCTYPE,
			[
				FakeField(
					"row_stage",
					"Select",
					label="Row Stage",
					description="Child row workflow stage.",
					options="draft\npublished",
				)
			],
			istable=True,
		)
		meta = FakeMeta(
			self.DOCTYPE,
			[
				FakeField("headline", "Data", label="Headline", description="Short headline."),
				FakeField(
					"stage",
					"Select",
					label="Stage",
					description="Defined workflow stage.",
					options="draft\npublished",
				),
				FakeField(
					"steps",
					"Table",
					label="Steps",
					description="Child workflow rows.",
					options=self.CHILD_DOCTYPE,
				),
			],
		)
		return CC114Sandbox(
			site="cc114-b.localhost",
			user="cc114-b@example.test",
			meta=meta,
			extra_metas=(child_meta,),
			translations={
				("draft", self.DOCTYPE): LABEL_DRAFT,
				("published", self.DOCTYPE): LABEL_PUBLISHED,
			},
			records=[
				{
					"name": self.RECORD,
					"modified": self.VERSION,
					"headline": "CC114-B-RECORD-HEADLINE-8820",
					"stage": "draft",
					"steps": [],
				}
			],
			site_config={"sdk_ai_fields": {self.DOCTYPE: ["stage"]}},
		)

	def test_cc_114_b_invented_option_code_is_rejected_without_adding_options(self):
		sandbox = self._build_sandbox()
		record = sandbox.documents[self.RECORD]
		stage_field = sandbox.meta.get_field("stage")
		suggester = FixedOptionSuggester(self.INVENTED_CODE)
		service = field_rules.SelectOptionService(
			field_rules.SelectOptionCatalog(),
			field_rules.field_policy_service(),
			suggester,
		)
		defined_choices = [
			{"value": "draft", "label": LABEL_DRAFT},
			{"value": "published", "label": LABEL_PUBLISHED},
		]

		with self.assertRaises(field_rules.InvalidSelectOptionError) as suggested_error:
			sandbox.run_in_site(
				lambda: sdk_mod.suggest_option(record, "stage", self.VERSION, service=service)
			)
		self.assertNotIn(self.INVENTED_CODE, str(suggested_error.exception))

		with self.assertRaises(field_rules.InvalidSelectOptionError) as preview_error:
			sandbox.run_in_site(
				lambda: sdk_mod.preview(
					record, {"field": "stage", "option": self.INVENTED_CODE}, self.VERSION
				)
			)
		self.assertNotIn(self.INVENTED_CODE, str(preview_error.exception))

		# GenUI rejects any attempt by the model to attach custom options or values to a select control.
		for malformed_component in (
			{"field": "stage", "type": "select", "choices": [{"value": self.INVENTED_CODE}]},
			{"field": "stage", "type": "select", "options": f"draft\npublished\n{self.INVENTED_CODE}"},
			{"field": "stage", "type": "text"},
		):
			with self.subTest(component=malformed_component), self.assertRaises(ValueError):
				sandbox.run_in_site(lambda comp=malformed_component: genui_mod.components(record, [comp]))

		denied_update = sandbox.call_mcp_tool(
			"plt_update_document",
			{"doctype": self.DOCTYPE, "name": self.RECORD, "data": {"stage": self.INVENTED_CODE}},
		)
		self.assertTrue(denied_update["isError"], denied_update)
		self.assertEqual(denied_update["structuredContent"]["error"]["code"], "invalid_arguments")
		self.assertNotIn(self.INVENTED_CODE, json.dumps(denied_update))

		denied_create = sandbox.call_mcp_tool(
			"plt_create_document",
			{"doctype": self.DOCTYPE, "data": {"headline": "Sample", "stage": self.INVENTED_CODE}},
		)
		self.assertTrue(denied_create["isError"], denied_create)
		self.assertEqual(denied_create["structuredContent"]["error"]["code"], "invalid_arguments")

		denied_child_row = sandbox.call_mcp_tool(
			"plt_update_document",
			{
				"doctype": self.DOCTYPE,
				"name": self.RECORD,
				"data": {"steps": [{"row_stage": self.INVENTED_CODE}]},
			},
		)
		self.assertTrue(denied_child_row["isError"], denied_child_row)
		self.assertEqual(denied_child_row["structuredContent"]["error"]["code"], "invalid_arguments")

		# No new option was added to the defined list, no proposal opened, and the record is untouched.
		self.assertEqual(stage_field.options, "draft\npublished")
		after_nodes = sandbox.run_in_site(lambda: sdk_mod.schema(record))
		stage_node = next(node for node in after_nodes if node["field"] == "stage")
		self.assertEqual(stage_node["choices"], defined_choices)

		schema_reply = sandbox.call_mcp_tool("plt_get_doctype_schema", {"doctype": self.DOCTYPE})
		self.assertFalse(schema_reply["isError"], schema_reply)
		mcp_stage = next(
			entry for entry in schema_reply["structuredContent"]["fields"] if entry["fieldname"] == "stage"
		)
		self.assertEqual(mcp_stage["options"], "draft\npublished")

		self.assertEqual(sandbox.proposals, {})
		self.assertFalse(record.saved)
		self.assertEqual(record.get("stage"), "draft")
		serialized_logs = json.dumps([sandbox.action_logs, sandbox.error_logs, sandbox.warning_logs])
		self.assertNotIn(self.INVENTED_CODE, serialized_logs)
		self.assertNotIn("CC114-B-RECORD-HEADLINE-8820", serialized_logs)


class TestCC114ServiceRules(unittest.TestCase):
	"""Constructor injection, live option refresh, permission gating and no-model fallback."""

	def test_constructor_validates_injected_collaborators(self):
		catalog = field_rules.SelectOptionCatalog()
		policy_service = field_rules.field_policy_service()
		with self.assertRaises(TypeError):
			field_rules.SelectOptionCatalog(meta_reader="not-callable")
		with self.assertRaises(TypeError):
			field_rules.SelectOptionCatalog(translator="not-callable")
		with self.assertRaises(TypeError):
			field_rules.GatewayOptionSuggester(route_reader="not-callable")
		with self.assertRaises(TypeError):
			field_rules.GatewayOptionSuggester(gateway_caller="not-callable")
		with self.assertRaises(TypeError):
			field_rules.SelectOptionService(None, policy_service)
		with self.assertRaises(TypeError):
			field_rules.SelectOptionService(catalog, None)
		with self.assertRaises(TypeError):
			field_rules.SelectOptionService(catalog, policy_service, suggester=object())

	def test_reads_updated_option_codes_at_runtime_without_stale_cache(self):
		doctype = "CC114 Dynamic Select Sample"
		priority_field = FakeField("priority", "Select", label="Priority", options="low\nhigh")
		meta = FakeMeta(doctype, [priority_field])
		sandbox = CC114Sandbox(
			site="cc114-dynamic.localhost",
			user="cc114-dynamic@example.test",
			meta=meta,
			translations={("low", doctype): "Low", ("high", doctype): "High", ("urgent", doctype): "Urgent"},
			records=[{"name": "CC114-DYN-1", "modified": "v1", "priority": "low"}],
			site_config={"sdk_ai_fields": {doctype: ["priority"]}},
		)
		record = sandbox.documents["CC114-DYN-1"]
		with self.assertRaises(field_rules.InvalidSelectOptionError):
			sandbox.run_in_site(
				lambda: sdk_mod.preview(record, {"field": "priority", "option": "urgent"}, "v1")
			)

		# A Property Setter updates the Select field's defined options on the server.
		priority_field.options = "low\nhigh\nurgent"
		refreshed = sandbox.run_in_site(
			lambda: sdk_mod.preview(record, {"field": "priority", "option": "urgent"}, "v1")
		)
		self.assertEqual((refreshed["option"], refreshed["label"]), ("urgent", "Urgent"))

	def test_permission_denial_sends_nothing_to_model_and_no_model_returns_manual_schema(self):
		doctype = "CC114 Guarded Select Sample"
		meta = FakeMeta(
			doctype,
			[FakeField("channel", "Select", label="Channel", options="email\nphone")],
		)
		suggester = FixedOptionSuggester("email")
		service = field_rules.SelectOptionService(
			field_rules.SelectOptionCatalog(),
			field_rules.field_policy_service(),
			suggester,
		)

		read_only_sandbox = CC114Sandbox(
			site="cc114-denied.localhost",
			user="cc114-denied@example.test",
			meta=meta,
			records=[{"name": "CC114-G-1", "modified": "v1", "channel": "email"}],
			site_config={"sdk_ai_fields": {doctype: ["channel"]}},
			can_write=False,
		)
		with self.assertRaises(PermissionError):
			read_only_sandbox.run_in_site(
				lambda: sdk_mod.suggest_option(
					read_only_sandbox.documents["CC114-G-1"], "channel", "v1", service=service
				)
			)
		self.assertEqual(suggester.calls, [])

		no_model_service = field_rules.SelectOptionService(
			field_rules.SelectOptionCatalog(),
			field_rules.field_policy_service(),
			FixedOptionSuggester("email", configured=False),
		)
		permitted_sandbox = CC114Sandbox(
			site="cc114-nomodel.localhost",
			user="cc114-nomodel@example.test",
			meta=meta,
			translations={("email", doctype): "E-posta", ("phone", doctype): "Telefon"},
			records=[{"name": "CC114-G-2", "modified": "v1", "channel": "email"}],
			site_config={"sdk_ai_fields": {doctype: ["channel"]}},
		)
		fallback = permitted_sandbox.run_in_site(
			lambda: sdk_mod.suggest_option(
				permitted_sandbox.documents["CC114-G-2"], "channel", "v1", service=no_model_service
			)
		)
		self.assertEqual(
			fallback,
			{
				"type": "field",
				"field": "channel",
				"editable": True,
				"mode": "manual",
				"choices": [
					{"value": "email", "label": "E-posta"},
					{"value": "phone", "label": "Telefon"},
				],
			},
		)

	def test_gateway_option_suggester_parses_structured_reply_and_enforces_enum(self):
		captured_calls: list[tuple[str, list[dict[str, str]], dict[str, typing.Any]]] = []

		def fake_gateway(route: str, messages: list[dict[str, str]], schema: dict[str, typing.Any]):
			captured_calls.append((route, messages, schema))
			return {"text": '{"option": "open"}'}

		suggester = field_rules.GatewayOptionSuggester(
			route_reader=lambda: "select-route",
			gateway_caller=fake_gateway,
		)
		self.assertTrue(suggester.is_configured())
		candidate = suggester.suggest("CC114 Ticket", "ticket_state", ("open", "closed"), "Customer asked")
		self.assertEqual(candidate, "open")
		self.assertEqual(len(captured_calls), 1)
		route_used, _messages, reply_schema = captured_calls[0]
		self.assertEqual(route_used, "select-route")
		self.assertEqual(reply_schema["properties"]["option"]["enum"], ["open", "closed"])

		unconfigured = field_rules.GatewayOptionSuggester(
			route_reader=lambda: None,
			gateway_caller=fake_gateway,
		)
		self.assertFalse(unconfigured.is_configured())
		self.assertIsNone(unconfigured.suggest("CC114 Ticket", "ticket_state", ("open", "closed")))

		for broken_reply in ({}, {"text": "   "}, {"text": "{bad"}, {"text": '{"extra": "open"}'}):
			bad_suggester = field_rules.GatewayOptionSuggester(
				route_reader=lambda: "select-route",
				gateway_caller=lambda *_a, reply_payload=broken_reply: reply_payload,
			)
			with self.subTest(reply=broken_reply), self.assertRaises(field_rules.InvalidSelectOptionError):
				bad_suggester.suggest("CC114 Ticket", "ticket_state", ("open", "closed"))


if __name__ == "__main__":
	unittest.main()
