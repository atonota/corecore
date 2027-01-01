# SPDX-License-Identifier: MIT
"""CC-107: assign an AI policy and permitted capabilities to every Frappe field.

Each test runs in its own isolated cc-107 sandbox (separate site, DocType, records, configuration
and action log) and calls the real MCP entry point `platform_core.api.ai.mcp`.
When Frappe is not installed locally, lightweight stand-in modules supply only the framework boundary.
"""

from __future__ import annotations

import importlib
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
FIXED_INSTANT = datetime(2026, 12, 23, 9, 45, tzinfo=UTC)


def _make_module(name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(name)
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
			schema = {
				"type": "object",
				"properties": {key: {} for key in cls._declared_fields},
			}
			if required:
				schema["required"] = required
			return schema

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
	"""Framework boundary modules required to import the real MCP and AI tool layer without a bench."""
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
		get_fullname=lambda user=None: "CC107 Tester",
		get_host_name=lambda: "cc107.localhost",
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
		local=SimpleNamespace(site="cc107.localhost", module_app={}),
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

	frappe_root.__path__ = []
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
			"frappe.permissions": _make_module(
				"frappe.permissions",
				has_permission=lambda *_args, **_kwargs: False,
				is_system_user=lambda *_args, **_kwargs: False,
			),
			"frappe.utils.password": _make_module(
				"frappe.utils.password", get_encryption_key=lambda: "cc107-test-key"
			),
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
		for mod_name, mod_entry in _stand_ins().items():
			sys.modules.setdefault(mod_name, mod_entry)
	return (
		importlib.import_module("frappe"),
		importlib.import_module("platform_core.api.ai"),
		importlib.import_module("platform_core.ai.fields"),
		importlib.import_module("platform_core.ai.registry"),
		importlib.import_module("platform_core.ai.schema_check"),
		importlib.import_module("platform_core.ai.store"),
		importlib.import_module("platform_core.ai.proposals"),
	)


frappe_mod, ai_api, field_rules, tool_registry, schema_check, ai_store, ai_proposals = _load_product_modules()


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
	"""Isolated Frappe Meta double for a single cc-107 DocType."""

	def __init__(
		self,
		name: str,
		fields: list[FakeField],
		*,
		module: str = "CC107 Sandbox",
		readable_levels: tuple[int, ...] = (0,),
		writable_levels: tuple[int, ...] = (0,),
	):
		self.name = name
		self.module = module
		self.description = f"Sandbox definition for {name}."
		self.custom = False
		self.istable = False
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
	"""Stored record double inside one cc-107 sandbox."""

	def __init__(self, doctype: str, fields_map: dict[str, typing.Any]):
		self.doctype = doctype
		self._fields_map = dict(fields_map)
		self.name = str(fields_map["name"])
		self.modified = str(fields_map.get("modified", "2026-12-23 09:45:00"))
		self.docstatus = int(fields_map.get("docstatus", 0))
		self.saved = False

	def get(self, key: str, default=None):
		return self._fields_map.get(key, default)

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


class CC107Sandbox:
	"""Isolated cc-107 test arena: owns its site, user, DocType, records, config and logs."""

	def __init__(
		self,
		*,
		site: str,
		user: str,
		meta: FakeMeta,
		records: list[dict[str, typing.Any]] | None = None,
		site_config: dict[str, typing.Any] | None = None,
		hooks: dict[str, typing.Any] | None = None,
	):
		self.site = site
		self.user = user
		self.meta = meta
		self.site_config = dict(site_config or {})
		self.hooks = dict(hooks or {})
		self.action_logs: list[dict[str, typing.Any]] = []
		self.proposals: dict[str, SimpleNamespace] = {}
		self.documents: dict[str, FakeDocument] = {
			str(row["name"]): FakeDocument(meta.name, row) for row in (records or [])
		}

	def call_mcp_tool(self, tool_name: str, arguments: dict[str, typing.Any]) -> dict[str, typing.Any]:
		"""Invoke the real `platform_core.api.ai.mcp` endpoint for one `tools/call` request."""
		rpc_body = json.dumps(
			{
				"jsonrpc": "2.0",
				"id": 1,
				"method": "tools/call",
				"params": {"name": tool_name, "arguments": arguments},
			}
		)
		fake_request = SimpleNamespace(
			method="POST",
			path="/api/method/platform_core.api.ai.mcp",
			is_json=True,
			accept_mimetypes={"application/json": True},
			body=rpc_body,
			get_data=lambda: rpc_body,
			headers={"Content-Type": "application/json", "Accept": "application/json"},
		)
		fake_local = SimpleNamespace(
			site=self.site,
			conf={**self.site_config, "db_name": self.site},
			module_app={frappe_mod.scrub(self.meta.module): "cc107_sample"},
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
			if doctype == self.meta.name:
				return self.meta
			raise frappe_mod.DoesNotExistError(doctype)

		def get_doc(doctype: str, name: str, for_update: bool = False) -> FakeDocument:
			if doctype == self.meta.name and name in self.documents:
				return self.documents[name]
			raise frappe_mod.DoesNotExistError(name)

		def get_list(
			doctype: str,
			fields: list[str] | None = None,
			filters: dict[str, typing.Any] | None = None,
			order_by: str | None = None,
			limit_start: int = 0,
			limit_page_length: int = 20,
		) -> list[dict[str, typing.Any]]:
			if doctype != self.meta.name:
				return []
			wanted = list(fields or ["name"])
			matched = []
			for stored in self.documents.values():
				raw_doc = stored.as_dict()
				if all(raw_doc.get(field_key) == expected for field_key, expected in (filters or {}).items()):
					matched.append({field_key: raw_doc.get(field_key) for field_key in wanted})
			return matched[limit_start : limit_start + limit_page_length]

		def insert_log(entry: dict[str, typing.Any]) -> str:
			log_id = f"LOG-{len(self.action_logs) + 1}"
			self.action_logs.append({"name": log_id, **entry})
			return log_id

		def open_proposal(tool, validated_args: dict[str, typing.Any]):
			preview = tool.preview(**validated_args)
			proposal_id = f"PROP-{len(self.proposals) + 1}"
			proposal_doc = SimpleNamespace(
				name=proposal_id,
				status="pending",
				target_doctype=preview.get("target_doctype"),
				target_name=preview.get("target_name"),
			)
			self.proposals[proposal_id] = proposal_doc
			envelope = {
				"status": "approval_required",
				"proposal_id": proposal_id,
				"risk_level": "R2",
				"preview": {
					"action": preview["action"],
					"summary": preview["summary"],
					"changes": preview["changes"],
				},
				"expires_at": "2026-12-23T12:55:00+03:00",
				"created_at": "2026-12-23T12:45:00+03:00",
			}
			return envelope, proposal_doc

		# The framework rate limiter also runs when the library is installed without a site.
		# Keep its counters inside this test. Never write synthetic activity to the site cache.
		counters = {}

		def increment(cache_key, amount):
			counters[cache_key] = counters.get(cache_key, 0) + amount
			return counters[cache_key]

		test_cache = SimpleNamespace(
			make_key=lambda key: key.encode(),
			get=counters.get,
			setex=lambda key, _seconds, count: counters.update({key: count}),
			incrby=increment,
		)
		patches = (
			patch.object(frappe_mod, "cache", test_cache, create=True),
			patch.object(frappe_mod, "request", fake_request, create=True),
			patch("platform_core.ai.fields._", lambda text, **options: text),
			patch("platform_core.ai.tools.write._", lambda text, **options: text),
			patch("platform_core.ai.mcp._", lambda text, **options: text),
			patch.object(frappe_mod, "local", fake_local, create=True),
			patch.object(frappe_mod, "session", fake_session, create=True),
			patch.object(frappe_mod, "conf", self.site_config, create=True),
			patch.object(frappe_mod, "db", fake_db, create=True),
			patch.object(frappe_mod, "get_meta", get_meta, create=True),
			patch.object(frappe_mod, "get_doc", get_doc, create=True),
			patch.object(frappe_mod, "get_list", get_list, create=True),
			patch.object(frappe_mod, "has_permission", lambda *_a, **_k: True, create=True),
			patch.object(frappe_mod, "get_installed_apps", lambda: [], create=True),
			patch.object(frappe_mod, "get_roles", lambda *_a, **_k: ["CC107 Member"], create=True),
			patch.object(
				frappe_mod,
				"get_hooks",
				lambda hook_name, *_a, **_k: list(self.hooks.get(hook_name, [])),
				create=True,
			),
			patch.object(frappe_mod, "get_request_header", lambda *_a, **_k: None, create=True),
			patch.object(frappe_mod, "clear_messages", lambda: None, create=True),
			# The sandbox member is a desk user. The shell metadata reads the user type (CC-P718).
			patch("platform_core.shell.metadata.is_system_user", lambda *_a, **_k: True),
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
		with ExitStack() as stack:
			for test_patch in patches:
				stack.enter_context(test_patch)
			http_response = ai_api.mcp()
		self.assert_valid_envelope(http_response)
		return http_response.json["result"]

	@staticmethod
	def assert_valid_envelope(http_response) -> None:
		if http_response.status_code != 200:
			raise AssertionError(f"Unexpected HTTP status {http_response.status_code}")


class TestCC107FieldAiPolicies(unittest.TestCase):
	"""CC-107-A and CC-107-B: field classification, capability lists and fail-closed outbound transfer."""

	def test_explicit_denials_and_computed_columns(self):
		service = field_rules.field_policy_service()
		for flag in (False, 0, "false", None):
			for attr in ("ai_outbound", "ai_approved"):
				field = FakeField("note", "Data")
				setattr(field, attr, flag)
				self.assertFalse(service.allows_outbound("Private", field))
			for key in ("approved", "outbound_allowed"):
				config = {"ai_field_policies": {"Private": {"total": {key: flag}}}}
				with patch.object(frappe_mod, "conf", config, create=True):
					meta = SimpleNamespace(name="Private", get_field=lambda name: None)
					self.assertFalse(field_rules.allows_report_column(meta, "total", "Data"))
					self.assertFalse(field_rules.allows_report_column(meta, "alias", "Data"))
		for field in (FakeField("note", "Data", read_only=1), FakeField("file", "Attach")):
			self.assertFalse(service.allows_write("Private", field))

	def test_cc_107_a_text_and_number_fields_have_distinct_capability_lists(self):
		"""CC-107-A: text and number fields are classified by type and get distinct capability lists."""
		meta = FakeMeta(
			"CC107 Text And Number Sample",
			[
				FakeField("summary", "Data", label="Summary", description="Editable text summary."),
				FakeField(
					"reference_code",
					"Small Text",
					label="Reference Code",
					description="Read-only reference text.",
					read_only=1,
				),
				FakeField("unit_price", "Currency", label="Unit Price", description="Editable price."),
				FakeField(
					"quantity",
					"Int",
					label="Quantity",
					description="Read-only item count.",
					read_only=1,
				),
			],
		)
		sandbox = CC107Sandbox(
			site="cc107-a.localhost",
			user="cc107-a@example.test",
			meta=meta,
			records=[
				{
					"name": "CC107-A-001",
					"summary": "Initial contract note",
					"reference_code": "REF-2026-107",
					"unit_price": 1450.75,
					"quantity": 3,
				}
			],
		)

		schema_reply = sandbox.call_mcp_tool("plt_get_doctype_schema", {"doctype": meta.name})
		self.assertFalse(schema_reply["isError"], schema_reply)
		schema_body = schema_reply["structuredContent"]

		schema_tool = next(
			tool for tool in tool_registry.builtin_tools() if tool.name == "plt_get_doctype_schema"
		)
		self.assertEqual(schema_check.problems(schema_body, schema_tool.output_schema), [])

		by_name = {entry["fieldname"]: entry for entry in schema_body["fields"]}
		self.assertEqual(by_name["summary"]["category"], "text")
		self.assertEqual(by_name["reference_code"]["category"], "text")
		self.assertEqual(by_name["unit_price"]["category"], "number")
		self.assertEqual(by_name["quantity"]["category"], "number")

		self.assertEqual(
			by_name["summary"]["capabilities"], ["read", "filter", "summarize", "translate", "draft"]
		)
		self.assertEqual(
			by_name["reference_code"]["capabilities"], ["read", "filter", "summarize", "translate"]
		)
		self.assertEqual(by_name["unit_price"]["capabilities"], ["read", "filter", "aggregate", "calculate"])
		self.assertEqual(by_name["quantity"]["capabilities"], ["read", "filter", "aggregate"])

		# Every field carries its own list instance and distinct capability combination.
		capability_lists = [entry["capabilities"] for entry in schema_body["fields"]]
		self.assertEqual(len({id(entry_caps) for entry_caps in capability_lists}), 4)
		self.assertEqual(len({tuple(entry_caps) for entry_caps in capability_lists}), 4)
		self.assertTrue(all(entry["outbound_allowed"] for entry in schema_body["fields"]))

		read_reply = sandbox.call_mcp_tool("plt_get_document", {"doctype": meta.name, "name": "CC107-A-001"})
		self.assertFalse(read_reply["isError"], read_reply)
		document = read_reply["structuredContent"]["document"]
		self.assertEqual(document["summary"], "Initial contract note")
		self.assertEqual(document["unit_price"], 1450.75)

		# Out-of-scope guardrails: model proposals never mutate the stored record, and logs hold no raw text.
		proposal_reply = sandbox.call_mcp_tool(
			"plt_update_document",
			{"doctype": meta.name, "name": "CC107-A-001", "data": {"summary": "Proposed revision"}},
		)
		self.assertFalse(proposal_reply["isError"], proposal_reply)
		self.assertEqual(proposal_reply["structuredContent"]["status"], "approval_required")
		self.assertFalse(sandbox.documents["CC107-A-001"].saved)
		self.assertEqual(sandbox.documents["CC107-A-001"].get("summary"), "Initial contract note")
		serialized_logs = json.dumps(sandbox.action_logs)
		self.assertNotIn("Initial contract note", serialized_logs)
		self.assertNotIn("Proposed revision", serialized_logs)

	def test_cc_107_b_new_and_undefined_fieldtype_closes_outbound_transfer(self):
		"""CC-107-B: a new or undefined field type gets no capabilities and blocks outbound transfer."""
		raw_unapproved_marker = "UNAPPROVED-QUANTUM-PAYLOAD-7741"
		meta = FakeMeta(
			"CC107 Undefined Type Sample",
			[
				FakeField("headline", "Data", label="Headline", description="Approved text headline."),
				FakeField(
					"quantum_state",
					"Quantum State",
					label="Quantum State",
					description="Newly introduced unrecognized field type.",
				),
			],
		)
		sandbox = CC107Sandbox(
			site="cc107-b-type.localhost",
			user="cc107-b1@example.test",
			meta=meta,
			records=[
				{
					"name": "CC107-B-001",
					"headline": "Approved public headline",
					"quantum_state": raw_unapproved_marker,
				}
			],
		)

		schema_reply = sandbox.call_mcp_tool("plt_get_doctype_schema", {"doctype": meta.name})
		self.assertFalse(schema_reply["isError"], schema_reply)
		by_name = {entry["fieldname"]: entry for entry in schema_reply["structuredContent"]["fields"]}

		self.assertEqual(by_name["headline"]["category"], "text")
		self.assertTrue(by_name["headline"]["outbound_allowed"])

		self.assertEqual(by_name["quantum_state"]["category"], "unknown")
		self.assertEqual(by_name["quantum_state"]["capabilities"], [])
		self.assertFalse(by_name["quantum_state"]["outbound_allowed"])
		self.assertFalse(by_name["quantum_state"]["readable"])
		self.assertFalse(by_name["quantum_state"]["writable"])

		# Reading the record must never transfer the unapproved undefined field to the model.
		read_reply = sandbox.call_mcp_tool("plt_get_document", {"doctype": meta.name, "name": "CC107-B-001"})
		self.assertFalse(read_reply["isError"], read_reply)
		self.assertEqual(read_reply["structuredContent"]["document"]["headline"], "Approved public headline")
		self.assertNotIn("quantum_state", read_reply["structuredContent"]["document"])
		self.assertNotIn(raw_unapproved_marker, json.dumps(read_reply))

		# Selecting, filtering, sorting or proposing writes on the unapproved field is denied.
		for list_args in (
			{"doctype": meta.name, "fields": ["name", "quantum_state"]},
			{"doctype": meta.name, "filters": {"quantum_state": raw_unapproved_marker}},
			{"doctype": meta.name, "order_by": "quantum_state asc"},
		):
			denied_list = sandbox.call_mcp_tool("plt_list_documents", list_args)
			self.assertTrue(denied_list["isError"], denied_list)
			self.assertEqual(denied_list["structuredContent"]["error"]["code"], "field_not_permitted")

		denied_write = sandbox.call_mcp_tool(
			"plt_update_document",
			{"doctype": meta.name, "name": "CC107-B-001", "data": {"quantum_state": "new-state"}},
		)
		self.assertTrue(denied_write["isError"], denied_write)
		self.assertEqual(denied_write["structuredContent"]["error"]["code"], "field_not_permitted")
		self.assertNotIn(raw_unapproved_marker, json.dumps(sandbox.action_logs))

	def test_cc_107_b_newly_added_unapproved_field_in_policy_closes_outbound_transfer(self):
		"""CC-107-B: when a DocType declares approved AI fields, a new undefined field cannot transfer out."""
		unapproved_note_marker = "UNAPPROVED-INTERNAL-DRAFT-9920"
		meta = FakeMeta(
			"CC107 Policy Governed Sample",
			[
				FakeField("approved_title", "Data", label="Approved Title"),
				FakeField("unapproved_draft", "Small Text", label="Unapproved Draft"),
			],
		)
		sandbox = CC107Sandbox(
			site="cc107-b-policy.localhost",
			user="cc107-b2@example.test",
			meta=meta,
			site_config={
				"ai_field_policies": {
					"CC107 Policy Governed Sample": {
						"approved_title": ["read", "summarize"],
					}
				}
			},
			records=[
				{
					"name": "CC107-B-002",
					"approved_title": "Visible title",
					"unapproved_draft": unapproved_note_marker,
				}
			],
		)

		schema_reply = sandbox.call_mcp_tool("plt_get_doctype_schema", {"doctype": meta.name})
		self.assertFalse(schema_reply["isError"], schema_reply)
		by_name = {entry["fieldname"]: entry for entry in schema_reply["structuredContent"]["fields"]}

		self.assertEqual(by_name["approved_title"]["capabilities"], ["read", "summarize"])
		self.assertTrue(by_name["approved_title"]["outbound_allowed"])

		self.assertEqual(by_name["unapproved_draft"]["category"], "text")
		self.assertEqual(by_name["unapproved_draft"]["capabilities"], [])
		self.assertFalse(by_name["unapproved_draft"]["outbound_allowed"])
		self.assertFalse(by_name["unapproved_draft"]["readable"])
		self.assertFalse(by_name["unapproved_draft"]["writable"])

		read_reply = sandbox.call_mcp_tool("plt_get_document", {"doctype": meta.name, "name": "CC107-B-002"})
		self.assertFalse(read_reply["isError"], read_reply)
		self.assertEqual(read_reply["structuredContent"]["document"]["approved_title"], "Visible title")
		self.assertNotIn("unapproved_draft", read_reply["structuredContent"]["document"])
		self.assertNotIn(unapproved_note_marker, json.dumps(read_reply))

		denied_list = sandbox.call_mcp_tool(
			"plt_list_documents", {"doctype": meta.name, "fields": ["name", "unapproved_draft"]}
		)
		self.assertTrue(denied_list["isError"], denied_list)
		self.assertEqual(denied_list["structuredContent"]["error"]["code"], "field_not_permitted")
		self.assertNotIn(unapproved_note_marker, json.dumps(sandbox.action_logs))

	def test_cc_107_b_report_and_child_table_omit_unapproved_fields(self):
		"""CC-107-B: child table rows and report columns also block outbound transfer on unapproved fields."""
		unapproved_child_marker = "CHILD-RAW-UNAPPROVED-4412"
		child_meta = FakeMeta(
			"CC107 Child Row Sample",
			[
				FakeField("note_text", "Data", label="Note Text"),
				FakeField("raw_vector", "Undefined Vector", label="Raw Vector"),
			],
		)
		child_meta.istable = True
		parent_meta = FakeMeta(
			"CC107 Parent With Child Sample",
			[
				FakeField("subject", "Data", label="Subject"),
				FakeField("entries", "Table", label="Entries", options=child_meta.name),
			],
		)
		sandbox = CC107Sandbox(
			site="cc107-b-child.localhost",
			user="cc107-b3@example.test",
			meta=parent_meta,
			records=[
				{
					"name": "CC107-B-003",
					"subject": "Parent record",
					"entries": [
						{
							"name": "ROW-1",
							"note_text": "Allowed child note",
							"raw_vector": unapproved_child_marker,
						}
					],
				}
			],
		)
		with (
			patch.object(frappe_mod, "conf", sandbox.site_config, create=True),
			patch.object(
				frappe_mod,
				"get_meta",
				lambda doctype: child_meta if doctype == child_meta.name else parent_meta,
				create=True,
			),
		):
			cleaned_parent = field_rules.clean(
				sandbox.documents["CC107-B-003"].as_dict(),
				parent_meta,
			)
			self.assertEqual(cleaned_parent["subject"], "Parent record")
			self.assertEqual(
				cleaned_parent["entries"],
				[{"name": "ROW-1", "note_text": "Allowed child note"}],
			)
			self.assertNotIn(unapproved_child_marker, json.dumps(cleaned_parent))
			self.assertTrue(field_rules.allows_report_column(child_meta, "note_text", "Data"))
			self.assertFalse(field_rules.allows_report_column(child_meta, "raw_vector", "Undefined Vector"))
			self.assertFalse(
				field_rules.allows_report_column(parent_meta, "computed_blob", "Undefined Vector")
			)
			self.assertTrue(field_rules.allows_report_column(parent_meta, "name", ""))

	def test_cc_107_policy_service_receives_collaborators_through_constructor(self):
		"""OOP rule: FieldPolicyService requires valid collaborators in its constructor."""
		classifier = field_rules.FieldTypeClassifier()
		approvals = field_rules.SiteFieldApprovalPolicy()
		service = field_rules.FieldPolicyService(classifier, approvals)
		self.assertIs(service.classifier, classifier)
		self.assertIs(service.approvals, approvals)

		with self.assertRaises(TypeError):
			field_rules.FieldPolicyService()
		for invalid in (None, object()):
			with self.assertRaises(TypeError):
				field_rules.FieldPolicyService(invalid, approvals)
			with self.assertRaises(TypeError):
				field_rules.FieldPolicyService(classifier, invalid)


if __name__ == "__main__":
	unittest.main()
