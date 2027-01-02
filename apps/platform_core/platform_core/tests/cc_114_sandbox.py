# SPDX-License-Identifier: MIT
"""CC-114: isolated per-site test arena and DocType, record and gateway test doubles."""

from __future__ import annotations

import json
import typing
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests.cc_114_stand_ins import (
	FIXED_INSTANT,
	ai_api,
	ai_proposals,
	ai_store,
	frappe_mod,
)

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
