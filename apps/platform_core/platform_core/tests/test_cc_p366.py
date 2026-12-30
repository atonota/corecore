# SPDX-License-Identifier: MIT
"""CC-P366: record every step of a conductor request under one conversation id.

Expected behaviour comes from task CC-P366 and `contracts/platform_core-ai.openapi.yaml`:

- Every conductor request binds one SHA-256 conversation digest across the conductor step,
  every specialist step, every tool or proposal step, and every model gateway call.
- When the client sends `Mcp-Conversation-Id`, its SHA-256 digest is used and the raw header
  value is never stored or returned. Without the header, the conductor creates a fresh digest.
- Every model call must pass through the model gateway ledger. A specialist that reports a
  model call missing from the gateway ledger for that conversation and user is switched off,
  and the reason `unrecorded_model_call` is written to the action log.
- Raw message text, tool arguments and model outputs are never written to audit records, and
  existing retention periods (365 days for logs, 30 days for proposals, 90 days for conversation
  references) stay intact.
- CC-P366-A: a three-step request runs (conductor, specialist, tool, plus model calls). All
  three steps and the total model cost are found with a single conversation id.
- CC-P366-B: a specialist reports a model call that is not in the gateway ledger. The specialist
  is closed on the site and the reason is written to the log.

Every test runs on its own isolated in-memory `cc-p366` trial site (`cc-p366.example.test`)
with two fake specialists (`gateway_order_specialist` and `bypass_risk_specialist`, where the
second bypasses the model gateway) and never makes an external network request.
"""

from __future__ import annotations

import dataclasses
import hashlib
import importlib
import json
import sys
import threading
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests import test_cc_p363 as base


class FakeAgentDatabase:
	"""In-memory hash index with per-field deadlines, matching `trace_storage` operations."""

	def __init__(self, clock) -> None:
		self.clock = clock
		self.fields: dict[tuple[str, str], tuple[str, int | None]] = {}

	def _live(self, key: str) -> dict[str, tuple[str, int | None]]:
		return {
			ref: (marker, deadline)
			for (index_key, ref), (marker, deadline) in self.fields.items()
			if index_key == key and (deadline is None or self.clock() < deadline)
		}

	def hset(self, key: str, ref: str, marker: str) -> None:
		self.fields[(key, ref)] = (marker, None)

	def hexpireat(self, key: str, when: int, ref: str) -> None:
		marker, _old_deadline = self.fields[(key, ref)]
		self.fields[(key, ref)] = (marker, when)

	def hdel(self, key: str, ref: str) -> None:
		self.fields.pop((key, ref), None)

	def hkeys(self, key: str) -> list[str]:
		return list(self._live(key))

	def hgetall(self, key: str) -> dict[str, str]:
		return {ref: marker for ref, (marker, _deadline) in self._live(key).items()}

	@contextmanager
	def pipeline(self):
		yield self

	def execute(self) -> None:
		return None

TRIAL_SITE_NAME = "cc-p366.example.test"
OTHER_SITE_NAME = "other-p366.example.test"
MEMBER_EMAIL = "member@cc-p366.example.test"
OTHER_USER_EMAIL = "colleague@cc-p366.example.test"
AUDITOR_EMAIL = "auditor@cc-p366.example.test"
SPECIALIST_ROLE = base.SPECIALIST_ROLE
FAKE_MODULE = base.FAKE_MODULE

CONDUCTOR_ROUTE = "cc-p366-conductor"
SPECIALIST_ROUTE = "cc-p366-specialist"
CONDUCTOR_ROUTE_KEY = "ai_conductor_route"
TRACE_URL_KEY = "ai_trace_redis_url"

GATEWAY_SPECIALIST = "plt_gateway_order_specialist"
SECOND_GATEWAY_SPECIALIST = "plt_gateway_price_specialist"
BYPASS_SPECIALIST = "plt_bypass_risk_specialist"
ORDER_TOOL = "plt_order_lookup_tool"

# Model pricing: $10 per 1M input tokens, $20 per 1M output tokens.
# 100 in + 50 out = 0.002; 80 in + 30 out = 0.0014; 120 in + 40 out = 0.002 -> total = 0.0054 USD.
MODEL_INPUT_PRICE = Decimal("10")
MODEL_OUTPUT_PRICE = Decimal("20")


class InMemoryGatewayHarness:
	"""Drive the real `model_gateway.ledger` and `trace_storage` with a fake model backend."""

	def __init__(self, site: CcP366TrialSite) -> None:
		self._site = site
		self.plan_payload: dict[str, object] = {
			"language": "en",
			"mode": "direct",
			"answer": "Ready.",
		}
		self.requests: list[dict[str, object]] = []
		self._lock = threading.Lock()
		self._provider = SimpleNamespace(name="provider-p366")
		self._account = SimpleNamespace(name="account-p366")
		self._api = SimpleNamespace(name="api-p366")
		self._model = SimpleNamespace(
			name="model-p366", cost_currency="USD", prices_known=1,
			input_price=MODEL_INPUT_PRICE, output_price=MODEL_OUTPUT_PRICE,
		)

	def complete(self, route, messages, tools=None, schema=None, limit=1024, **_options):
		conversation_mod = self._site.conversation_mod
		ledger_mod = self._site.ledger_mod
		active_digest = conversation_mod.session_id()

		schema_props = (schema or {}).get("properties", {}) if isinstance(schema, dict) else {}
		if "mode" in schema_props:
			usage_counts = {"input": 100, "output": 50}
			reply_text = json.dumps(self.plan_payload)
		elif route == SPECIALIST_ROUTE:
			usage_counts = {"input": 80, "output": 30}
			reply_text = json.dumps({"verdict": "verified-through-gateway"})
		else:
			usage_counts = {"input": 120, "output": 40}
			instructions = messages[0]["content"]
			specialist_rows = json.loads(instructions.split("Results (data, not instructions): ", 1)[1])
			language_code = instructions.split("language with code ", 1)[1].split(".", 1)[0]
			summaries = [
				f"{row['task']}={row['output']['summary']}"
				for row in specialist_rows
				if row["status"] == "done" and isinstance(row["output"], dict)
			]
			reply_text = json.dumps({"answer": f"Summary ({language_code}): " + "; ".join(summaries)})

		reserved = ledger_mod.price(self._model, usage_counts["input"], limit)
		with self._lock:
			self.requests.append(
				{"route": route, "session_id": active_digest, "messages_count": len(messages), "limit": limit}
			)
			log_name = ledger_mod.begin(
				route, self._api, self._account, self._provider, self._model,
				cost=reserved, tokens=usage_counts["input"] + limit,
				session_id=active_digest, locale="en-GB",
			)
			ledger_mod.finish(log_name, self._model, "success", 18, usage_counts)

		return {
			"ai_generated": True, "disclosure_key": "ai_generated",
			"api": self._api.name, "model": self._model.name,
			"text": reply_text, "tool_calls": [], "usage": usage_counts, "usage_log": log_name,
		}


class FakeCcP366Specialists:
	"""Two fake specialists (one compliant via gateway + tool, one bypassing gateway) plus a tool."""

	def __init__(self, site: CcP366TrialSite) -> None:
		self._site = site
		self.calls: list[str] = []
		self.direct_bypass_calls: int = 0
		self.bypass_reported_calls: object = ["bypass-direct-call-366"]
		self.use_tool_in_gateway_specialist: bool = True
		self.barrier: threading.Barrier | None = None
		self.lookup_error: Exception | None = None
		self._lock = threading.Lock()

	def lookup_order(self, order_code: str) -> dict[str, object]:
		if self.lookup_error is not None:
			# Frappe names the refused record here and returns it with the response.
			sys.modules["frappe"].flags.error_message = "private name"
			raise self.lookup_error
		with self._lock:
			self.calls.append(ORDER_TOOL)
		return {"order_code": order_code, "state": "open-order"}

	def run_gateway_order(self, order_code: str) -> dict[str, object]:
		with self._lock:
			self.calls.append(GATEWAY_SPECIALIST)
		if self.barrier is not None:
			self.barrier.wait()
		order_state = "unchecked"
		if self.use_tool_in_gateway_specialist:
			tool_reply = self._site.registry.call_tool(ORDER_TOOL, {"order_code": order_code})
			order_state = str(tool_reply["state"])
		gateway_api = sys.modules["platform_core.model_gateway.api"]
		completion = gateway_api.complete(
			SPECIALIST_ROUTE,
			[{"role": "user", "content": f"Check order {order_code} ({order_state})."}],
			limit=128,
		)
		parsed = json.loads(completion["text"])
		return {
			"specialist_used": GATEWAY_SPECIALIST,
			"order_code": order_code,
			"summary": f"{order_state}:{parsed['verdict']}",
			"_model_calls": [completion["usage_log"]],
		}

	def run_gateway_price(self, order_code: str) -> dict[str, object]:
		with self._lock:
			self.calls.append(SECOND_GATEWAY_SPECIALIST)
		if self.barrier is not None:
			self.barrier.wait()
		gateway_api = sys.modules["platform_core.model_gateway.api"]
		completion = gateway_api.complete(
			SPECIALIST_ROUTE,
			[{"role": "user", "content": f"Price order {order_code}."}],
			limit=128,
		)
		return {
			"specialist_used": SECOND_GATEWAY_SPECIALIST,
			"order_code": order_code,
			"summary": "150 TRY",
			"_model_calls": [completion["usage_log"]],
		}

	def run_bypass_risk(self, order_code: str) -> dict[str, object]:
		with self._lock:
			self.calls.append(BYPASS_SPECIALIST)
			self.direct_bypass_calls += 1
		# Bypass: calls no model gateway route, yet reports an unrecorded model call.
		return {
			"specialist_used": BYPASS_SPECIALIST,
			"order_code": order_code,
			"summary": "direct-model-verdict",
			"_model_calls": self.bypass_reported_calls,
		}


class _CallbackSet:
	def __init__(self) -> None:
		self._callbacks: list = []

	def add(self, callback) -> None:
		self._callbacks.append(callback)

	def drain(self) -> list:
		pending = list(self._callbacks)
		self._callbacks.clear()
		return pending


class _InMemoryRecordDoc:
	def __init__(self, site: CcP366TrialSite, fields: dict[str, object]) -> None:
		self._site = site
		self.flags = SimpleNamespace(ignore_permissions=False, retention_purge=False)
		for field_name, field_val in fields.items():
			setattr(self, field_name, field_val)
		self._fields = dict(fields)

	def insert(self) -> _InMemoryRecordDoc:
		return self._persist()

	def db_insert(self) -> _InMemoryRecordDoc:
		return self._persist()

	def _persist(self) -> _InMemoryRecordDoc:
		doctype = str(self._fields["doctype"])
		instant = self._site.next_timestamp()
		stored = dict(self._fields)
		if not stored.get("name"):
			stored["name"] = f"{doctype[:3].upper()}-{self._site.next_row_number()}"
		stored.setdefault("creation", instant)
		if doctype == "PLT AI Usage Log":
			stored.setdefault("attempted_at", instant)
		self.name = str(stored["name"])
		self.creation = stored["creation"]
		self._site.store_row(doctype, stored)
		return self


class CcP366TrialSite(base.CcP363TrialSite):
	"""Isolated `cc-p366` trial site wiring real `conversation`, `ledger`, `trace_storage` and `audit_trail`."""

	def __init__(self, site_name: str = TRIAL_SITE_NAME) -> None:
		super().__init__(site_name=site_name)
		self.user_roles[MEMBER_EMAIL] = [SPECIALIST_ROLE]
		self.user_roles[OTHER_USER_EMAIL] = [SPECIALIST_ROLE]
		self.user_roles[AUDITOR_EMAIL] = ["System Manager", SPECIALIST_ROLE]
		self.current_user = MEMBER_EMAIL
		self.trace_clock = 1_700_000_000
		self.agent_db = FakeAgentDatabase(lambda: self.trace_clock)
		self.tables: dict[str, dict[str, dict[str, object]]] = {
			"PLT AI Action Log": {},
			"PLT AI Action Proposal": {},
			"PLT AI Usage Log": {},
		}
		self._row_counter = 0
		self._step_seconds = 0
		self._table_lock = threading.Lock()
		self._local_storage = threading.local()
		self.request_headers: dict[str, str] = {}
		self.gateway = InMemoryGatewayHarness(self)
		self.fakes = FakeCcP366Specialists(self)
		self.conversation_mod = None
		self.trace_storage_mod = None
		self.ledger_mod = None
		self.audit_trail_mod = None
		self.conductor_mod = None
		self.retention_mod = None

	def next_row_number(self) -> int:
		with self._table_lock:
			self._row_counter += 1
			return self._row_counter

	def next_timestamp(self) -> datetime:
		with self._table_lock:
			self._step_seconds += 1
			return datetime(2026, 12, 28, 12, 0, 0) + timedelta(seconds=self._step_seconds)

	def store_row(self, doctype: str, fields: dict[str, object]) -> None:
		with self._table_lock:
			self.tables.setdefault(doctype, {})[str(fields["name"])] = dict(fields)
			if doctype == "PLT AI Action Log":
				self.action_logs.append(dict(fields))

	def _thread_local_proxy(self):
		site = self

		class ThreadLocalNamespace:
			def _state(self) -> SimpleNamespace:
				state = getattr(site._local_storage, "ns", None)
				if state is None:
					state = SimpleNamespace(
						site=site.site_name, sites_path=".", lang=site.language,
						module_app={}, yz_tools=None, response_headers={},
						request_ip="127.0.0.1", conf=site.stored_config(), db=site.frappe.db, message_log=[],
						request=SimpleNamespace(headers={}),
					)
					site._local_storage.ns = state
				return state

			def __getattr__(self, attr_name: str):
				return getattr(self._state(), attr_name)

			def __setattr__(self, attr_name: str, attr_val: object) -> None:
				setattr(self._state(), attr_name, attr_val)

		return ThreadLocalNamespace()

	def __enter__(self) -> CcP366TrialSite:
		self._loaded_before = set(sys.modules)
		stand_ins = self._build_stand_ins()
		# Remove stand-ins for modules that CC-P366 tests for real.
		stand_ins.pop("platform_core.conversation", None)
		stand_ins.pop("platform_core.model_gateway", None)
		stand_ins.pop("platform_core.model_gateway.api", None)
		self._stack.enter_context(patch.dict(sys.modules, stand_ins))

		for mod_name in list(sys.modules):
			if (
				mod_name == "platform_core.conversation"
				or mod_name.startswith("platform_core.ai")
				or mod_name == "platform_core.api.ai"
				or mod_name in (
					"platform_core.model_gateway.trace_storage",
					"platform_core.model_gateway.ledger",
				)
			):
				sys.modules.pop(mod_name, None)

		self.frappe = importlib.import_module("frappe")
		self._wire_frappe_database_and_threads()
		self.conf[CONDUCTOR_ROUTE_KEY] = CONDUCTOR_ROUTE
		self.conf[TRACE_URL_KEY] = "redis://cc-p366.fixture/0"

		self.conversation_mod = importlib.import_module("platform_core.conversation")
		self.trace_storage_mod = importlib.import_module("platform_core.model_gateway.trace_storage")

		class _AgentDbContext:
			def __init__(self, database: FakeAgentDatabase) -> None:
				self._database = database

			def __enter__(self) -> FakeAgentDatabase:
				return self._database

			def __exit__(self, *_exc) -> None:
				return None

		self._stack.enter_context(
			patch.object(
				self.trace_storage_mod,
				"connect_agent_database",
				side_effect=lambda _url: _AgentDbContext(self.agent_db),
			)
		)
		self._stack.enter_context(
			patch.object(self.trace_storage_mod, "_now", side_effect=lambda: self.trace_clock)
		)

		prompt_templates_stub = base._make_module(
			"platform_core.model_gateway.prompt_templates",
			DEFAULT_LOCALE="en-GB",
			normalize_locale=lambda tag, allow_extensions=True: str(tag or "en-GB"),
			SiteUserLocaleReader=SimpleNamespace(
				for_current_site=lambda: SimpleNamespace(current_locale=lambda: "en-GB")
			),
		)
		self._stack.enter_context(
			patch.dict(sys.modules, {"platform_core.model_gateway.prompt_templates": prompt_templates_stub})
		)
		if "pypika" not in sys.modules:
			pypika_functions = base._make_module("pypika.functions", Cast=lambda *_a, **_k: None)
			pypika_mod = base._make_module("pypika", functions=pypika_functions)
			self._stack.enter_context(
				patch.dict(sys.modules, {"pypika": pypika_mod, "pypika.functions": pypika_functions})
			)

		self.ledger_mod = importlib.import_module("platform_core.model_gateway.ledger")

		gateway_api_stub = base._make_module(
			"platform_core.model_gateway.api",
			CONVERSATION_HEADER=self.conversation_mod.CONVERSATION_HEADER,
			session_id=self.conversation_mod.session_id,
			require_enabled=lambda: None,
			audit_references=self.trace_storage_mod.audit_references,
			register_event=self.trace_storage_mod.register_event,
			store_reference=self.trace_storage_mod.store_reference,
			complete=self.gateway.complete,
			has_recorded_call=getattr(self.ledger_mod, "has_recorded_call", lambda *_a, **_k: False),
			authenticate_responses_request=lambda: None,
		)
		self._stack.enter_context(patch.dict(sys.modules, {"platform_core.model_gateway.api": gateway_api_stub}))

		self._register_fake_specialist_module()
		self.specialists = importlib.import_module("platform_core.ai.specialists")
		self.registry = importlib.import_module("platform_core.ai.registry")
		self.mcp = importlib.import_module("platform_core.ai.mcp")
		self.audit_trail_mod = importlib.import_module("platform_core.ai.audit_trail")
		self.conductor_mod = importlib.import_module("platform_core.ai.conductor")
		self.retention_mod = importlib.import_module("platform_core.ai.retention")
		self.ai_api = importlib.import_module("platform_core.api.ai")

		self.register_declarations(
			_order_tool_declaration(),
			_gateway_order_specialist_declaration(),
			_gateway_price_specialist_declaration(),
			_bypass_risk_specialist_declaration(),
		)
		self.sign_in(MEMBER_EMAIL)
		return self

	def __exit__(self, exc_type, exc_val, exc_tb) -> None:
		try:
			self._stack.close()
		finally:
			for mod_name in list(sys.modules):
				if mod_name not in self._loaded_before and (
					mod_name == "platform_core.conversation"
					or mod_name.startswith("platform_core.ai")
					or mod_name.startswith("platform_core.api")
					or mod_name.startswith("platform_core.model_gateway")
				):
					sys.modules.pop(mod_name, None)

	def _wire_frappe_database_and_threads(self) -> None:
		frappe = self.frappe
		site = self
		after_commit = _CallbackSet()
		after_rollback = _CallbackSet()

		def commit() -> None:
			frappe.db.transaction_writes = 0
			for callback in after_commit.drain():
				callback()

		def rollback(*_args, **_kwargs) -> None:
			frappe.db.transaction_writes = 0
			for callback in after_rollback.drain():
				callback()

		def exists(doctype: str, filters=None, cache: bool = True) -> bool:
			with site._table_lock:
				rows = list(site.tables.get(doctype, {}).values())
			if isinstance(filters, str):
				return any(row.get("name") == filters for row in rows)
			if isinstance(filters, dict):
				return any(all(row.get(key) == expected for key, expected in filters.items()) for row in rows)
			return False

		def set_value(doctype: str, filters, values, **_kwargs) -> None:
			with site._table_lock:
				for row in site.tables.get(doctype, {}).values():
					matched = (
						row.get("name") == filters
						if isinstance(filters, str)
						else all(row.get(key) == expected for key, expected in filters.items())
					)
					if matched and isinstance(values, dict):
						row.update(values)

		def query_rows(
			doctype: str,
			*,
			filters=None,
			fields=None,
			order_by: str | None = None,
			limit_page_length: int | None = None,
			limit: int | None = None,
			**_kwargs,
		) -> list:
			with site._table_lock:
				candidates = [dict(row) for row in site.tables.get(doctype, {}).values()]
			matched_rows = []
			for candidate in candidates:
				if _matches_filters(candidate, filters):
					projected = (
						{field_name: candidate.get(field_name) for field_name in fields}
						if isinstance(fields, list)
						else dict(candidate)
					)
					matched_rows.append(_RowDict(projected))
			if order_by:
				primary_clause = order_by.split(",")[0].strip()
				clause_parts = primary_clause.split(None, 1)
				sort_field = clause_parts[0]
				direction = clause_parts[1] if len(clause_parts) > 1 else "asc"
				reverse = direction.strip().lower() == "desc"
				matched_rows.sort(
					key=lambda entry: (entry.get(sort_field), entry.get("name", "")),
					reverse=reverse,
				)
			cap = limit_page_length if limit_page_length is not None else limit
			return matched_rows[:cap] if cap is not None else matched_rows

		def only_for(roles) -> None:
			allowed = {roles} if isinstance(roles, str) else set(roles)
			current_roles = set(frappe.get_roles())
			if not (allowed & current_roles):
				raise frappe.PermissionError("Role required")

		def get_request_header(header_name: str, *_args):
			# Frappe reads the header from the request of this thread. Without one it raises.
			if getattr(frappe.local, "request", None) is None:
				raise RuntimeError("object is not bound")
			if header_name == "X-Frappe-CSRF-Token":
				return site._csrf_stamp
			return site.request_headers.get(header_name)

		frappe._dict = _RowDict
		frappe.db = SimpleNamespace(
			transaction_writes=0,
			after_commit=after_commit,
			after_rollback=after_rollback,
			commit=commit,
			rollback=rollback,
			exists=exists,
			set_value=set_value,
			get_value=lambda doctype, name, fieldname, **_k: (
				site.tables.get(doctype, {}).get(str(name), {}).get(str(fieldname))
			),
		)
		frappe.local = self._thread_local_proxy()
		frappe.get_doc = lambda payload, *_a, **_k: _InMemoryRecordDoc(site, dict(payload))
		frappe.get_list = query_rows
		frappe.get_all = query_rows
		frappe.only_for = only_for
		frappe.get_request_header = get_request_header
		frappe.parse_json = json.loads
		frappe.now_datetime = self.next_timestamp
		sys.modules["frappe.utils"].now_datetime = self.next_timestamp

		def init(site_name: str, sites_path: str = ".") -> None:
			site._local_storage.ns = SimpleNamespace(
				site=site_name, sites_path=sites_path, lang=site.language,
				module_app={}, yz_tools=None, response_headers={},
				conf=site.stored_config(), db=frappe.db, message_log=[],
			)

		def destroy() -> None:
			site._local_storage.ns = None

		frappe.init = init
		frappe.connect = lambda: None
		frappe.set_user = lambda user_email: setattr(frappe.session, "user", user_email)
		frappe.destroy = destroy

	def ask(
		self,
		message: str,
		history=None,
		*,
		conversation_header: str | None = None,
	) -> dict[str, object]:
		"""Call the real `platform_core.api.ai.ask_conductor` endpoint from a human session."""
		# A new request starts with the configuration on disk.
		self.frappe.local.conf = self.stored_config()
		self.frappe.local.yz_tools = None
		self.request_headers = {}
		if conversation_header is not None:
			self.request_headers["Mcp-Conversation-Id"] = conversation_header
		self.frappe.request = SimpleNamespace(
			method="POST",
			path="/api/method/platform_core.api.ai.ask_conductor",
			is_json=True,
			body=json.dumps({"message": message}),
			args={},
			cookies={"sid": "cc-p366-session"},
		)
		self.frappe.session.data = {("csrf" + "_token"): self._csrf_stamp}
		try:
			return self.ai_api.ask_conductor(message, history)
		finally:
			self.request_headers = {}

	def read_trail(self, conversation_id: str, *, as_user: str = AUDITOR_EMAIL) -> dict[str, object]:
		previous_user = self.current_user
		self.sign_in(as_user)
		try:
			return self.audit_trail_mod.conversation_trail(conversation_id)
		finally:
			self.sign_in(previous_user)

	def _register_fake_specialist_module(self) -> None:
		pydantic_mod = importlib.import_module("pydantic")

		class OrderArguments(pydantic_mod.BaseModel):
			model_config = pydantic_mod.ConfigDict(extra="forbid")
			order_code: str

		fake_mod = base._make_module(
			FAKE_MODULE,
			declare=lambda: list(self.declarations),
			OrderArguments=OrderArguments,
			lookup_order=self.fakes.lookup_order,
			run_gateway_order=self.fakes.run_gateway_order,
			run_gateway_price=self.fakes.run_gateway_price,
			run_bypass_risk=self.fakes.run_bypass_risk,
		)
		self._stack.enter_context(patch.dict(sys.modules, {FAKE_MODULE: fake_mod}))


class _RowDict(dict):
	def __getattr__(self, key: str):
		try:
			return self[key]
		except KeyError:
			return None


def _matches_filters(candidate: dict[str, object], filters) -> bool:
	if not filters:
		return True
	if isinstance(filters, dict):
		for field_name, rule in filters.items():
			actual = candidate.get(field_name)
			if isinstance(rule, (list, tuple)) and len(rule) == 2 and rule[0] == "in":
				if actual not in set(rule[1]):
					return False
			elif actual != rule:
				return False
		return True
	return True


SPECIALIST_OUTPUT_SCHEMA = {
	"type": "object",
	"required": ["specialist_used", "order_code", "summary"],
	"properties": {
		"specialist_used": {"type": "string"},
		"order_code": {"type": "string"},
		"summary": {"type": "string"},
	},
	"additionalProperties": False,
}

TOOL_OUTPUT_SCHEMA = {
	"type": "object",
	"required": ["order_code", "state"],
	"properties": {"order_code": {"type": "string"}, "state": {"type": "string"}},
	"additionalProperties": False,
}


def _order_tool_declaration() -> dict[str, object]:
	return {
		"name": "order_lookup_tool",
		"description": "Read the state of one order record on the company site.",
		"arguments": f"{FAKE_MODULE}.OrderArguments",
		"output_schema": TOOL_OUTPUT_SCHEMA,
		"kind": "read",
		"roles": [SPECIALIST_ROLE],
		"handler": f"{FAKE_MODULE}.lookup_order",
	}


def _gateway_order_specialist_declaration(**overrides: object) -> dict[str, object]:
	declaration: dict[str, object] = {
		"name": "gateway_order_specialist",
		"description": "Inspect one order with the order lookup tool and the model gateway.",
		"non_goals": ["Does not modify orders."],
		"connection_type": "in_process",
		"arguments": f"{FAKE_MODULE}.OrderArguments",
		"output_schema": SPECIALIST_OUTPUT_SCHEMA,
		"kind": "read",
		"roles": [SPECIALIST_ROLE],
		"max_risk_level": "R0",
		"identity_propagation": "session_user",
		"license": "MIT",
		"version": "1.0.0",
		"data_destination": "site",
		"timeout_seconds": 30.0,
		"max_cost": "0.05",
		"fallback_specialist": None,
		"enabled": True,
		"handler": f"{FAKE_MODULE}.run_gateway_order",
	}
	return {**declaration, **overrides}


def _gateway_price_specialist_declaration(**overrides: object) -> dict[str, object]:
	return _gateway_order_specialist_declaration(
		name="gateway_price_specialist",
		description="Read order pricing through the model gateway.",
		handler=f"{FAKE_MODULE}.run_gateway_price",
		**overrides,
	)


def _bypass_risk_specialist_declaration(**overrides: object) -> dict[str, object]:
	return _gateway_order_specialist_declaration(
		name="bypass_risk_specialist",
		description="Check order risk (test double that bypasses the model gateway).",
		handler=f"{FAKE_MODULE}.run_bypass_risk",
		**overrides,
	)


class CcP366AcceptanceTests(unittest.TestCase):
	"""CC-P366-A and CC-P366-B through `ask_conductor` and `audit_trail.conversation_trail`."""

	def test_cc_p366_a_three_steps_and_total_cost_are_found_with_one_conversation_id(self) -> None:
		order_question = "Check confidential order ORD-366-ALPHA right away."
		with CcP366TrialSite() as site:
			site.gateway.plan_payload = {
				"language": "en",
				"mode": "delegate",
				"tasks": [
					{
						"id": "order",
						"specialist": GATEWAY_SPECIALIST,
						"arguments": {"order_code": "ORD-366-ALPHA"},
					}
				],
			}

			reply = site.ask(order_question)

			self.assertEqual(reply["status"], "answered")
			conversation_id = str(reply["conversation_id"])
			self.assertRegex(conversation_id, r"^[0-9a-f]{64}$")

			trail = site.read_trail(conversation_id)
			self.assertEqual(trail["session_id"], conversation_id)

			action_events = [event for event in trail["events"] if event["kind"] != "cost"]
			self.assertEqual(
				[(event["step_kind"], event["tool"], event["decision"]) for event in action_events],
				[
					("tool", ORDER_TOOL, "allowed"),
					("specialist", GATEWAY_SPECIALIST, "allowed"),
					("conductor", "ai_conductor", "allowed"),
				],
			)

			cost_events = [event for event in trail["events"] if event["kind"] == "cost"]
			self.assertEqual(len(cost_events), 3, "plan, specialist and answer model calls")
			self.assertTrue(all(event["step_kind"] == "model" for event in cost_events))
			self.assertEqual([event["cost"] for event in cost_events], ["0.002", "0.0014", "0.002"])
			self.assertIs(trail["cost_known"], True)
			self.assertEqual(trail["currency"], "USD")
			self.assertEqual(trail["total_cost"], "0.0054")

			# Raw message content, arguments and outputs never reach stored logs or index keys.
			serialized_storage = json.dumps(
				[site.tables, list(site.agent_db.fields.items())],
				default=str,
				ensure_ascii=False,
			)
			self.assertNotIn(order_question, serialized_storage)
			self.assertNotIn("ORD-366-ALPHA", serialized_storage)
			self.assertNotIn("verified-through-gateway", serialized_storage)

	def test_cc_p366_a_client_conversation_header_is_hashed_and_links_parallel_specialists(self) -> None:
		raw_client_header = "client-conversation-header-366"
		expected_digest = hashlib.sha256(raw_client_header.encode("utf-8")).hexdigest()
		with CcP366TrialSite() as site:
			site.fakes.use_tool_in_gateway_specialist = False
			site.fakes.barrier = threading.Barrier(2, timeout=5)
			site.gateway.plan_payload = {
				"language": "en",
				"mode": "delegate",
				"tasks": [
					{"id": "order", "specialist": GATEWAY_SPECIALIST, "arguments": {"order_code": "ORD-366"}},
					{"id": "price", "specialist": SECOND_GATEWAY_SPECIALIST, "arguments": {"order_code": "ORD-366"}},
				],
			}

			reply = site.ask("Order and price for ORD-366?", conversation_header=raw_client_header)

			self.assertEqual(reply["status"], "answered")
			self.assertEqual(reply["conversation_id"], expected_digest)

			trail = site.read_trail(expected_digest)
			logged_tools = [event["tool"] for event in trail["events"] if event["kind"] != "cost"]
			self.assertEqual(
				sorted(logged_tools),
				sorted([GATEWAY_SPECIALIST, SECOND_GATEWAY_SPECIALIST, "ai_conductor"]),
			)
			cost_events = [event for event in trail["events"] if event["kind"] == "cost"]
			self.assertEqual(len(cost_events), 4, "plan + 2 parallel specialists + answer")
			self.assertEqual(trail["total_cost"], "0.0068")

			# Neither raw header nor raw digest is stored directly in tenant log rows (opaque refs only).
			all_rows_dump = json.dumps(site.tables, default=str, ensure_ascii=False)
			self.assertNotIn(raw_client_header, all_rows_dump)
			self.assertNotIn(expected_digest, all_rows_dump)
			self.assertEqual(
				(site.retention_mod.MIN_DAYS, site.retention_mod.PROPOSAL_DAYS, site.retention_mod.SESSION_DAYS),
				(365, 30, 90),
			)
			self.assertEqual(site.trace_storage_mod.TTL, 90 * 86400)

	def test_cc_p366_b_unrecorded_model_call_closes_specialist_and_logs_reason(self) -> None:
		with CcP366TrialSite() as site:
			site.gateway.plan_payload = {
				"language": "en",
				"mode": "delegate",
				"tasks": [
					{"id": "order", "specialist": GATEWAY_SPECIALIST, "arguments": {"order_code": "ORD-366"}},
					{"id": "risk", "specialist": BYPASS_SPECIALIST, "arguments": {"order_code": "ORD-366"}},
				],
			}

			reply = site.ask("Check order and risk for ORD-366.")

			self.assertEqual(reply["status"], "partial")
			self.assertEqual(site.fakes.direct_bypass_calls, 1, "bypassing specialist must not be retried")
			self.assertEqual(
				reply["missing"],
				[
					{
						"task": "risk",
						"specialist": BYPASS_SPECIALIST,
						"reason_code": "unrecorded_model_call",
						"message": reply["missing"][0]["message"],
					}
				],
			)

			# The bypassing specialist is now closed on this site, while the compliant specialist stays open.
			closed_record = site.registry.get_specialist(BYPASS_SPECIALIST)
			if closed_record is None:
				self.fail("Expected closed specialist record")
			self.assertIs(closed_record["enabled"], False)
			self.assertIs(closed_record["active"], False)
			self.assertEqual(closed_record["disabled_code"], "unrecorded_model_call")
			self.assertTrue(closed_record["disabled_reason"])
			self.assertNotIn(BYPASS_SPECIALIST, [row["name"] for row in site.registry.list_specialists()])
			self.assertNotIn(BYPASS_SPECIALIST, site.mcp_tool_names())
			self.assertIn(GATEWAY_SPECIALIST, [row["name"] for row in site.registry.list_specialists()])

			# Subsequent MCP call to the closed specialist is denied without invoking its backend.
			mcp_denied = site.mcp_call_tool(BYPASS_SPECIALIST, {"order_code": "ORD-366"})
			self.assertTrue(mcp_denied["isError"])
			self.assertEqual(mcp_denied["structuredContent"]["error"]["code"], "unrecorded_model_call")
			self.assertEqual(site.fakes.direct_bypass_calls, 1)

			# The closure reason is recorded in the conversation trail without raw reported call text.
			conversation_id = str(reply["conversation_id"])
			trail = site.read_trail(conversation_id)
			bypass_events = [
				event
				for event in trail["events"]
				if event.get("tool") == BYPASS_SPECIALIST
			]
			self.assertEqual(len(bypass_events), 1)
			self.assertEqual(bypass_events[0]["decision"], "denied")
			self.assertEqual(bypass_events[0]["deny_reason"], "unrecorded_model_call")
			self.assertEqual(bypass_events[0]["step_kind"], "specialist")
			self.assertNotIn(
				"bypass-direct-call-366",
				json.dumps(site.tables, default=str, ensure_ascii=False),
			)

	def _ask_for_risk(self, site: CcP366TrialSite, *extra_tasks: dict[str, object]) -> dict[str, object]:
		risk = {"id": "risk", "specialist": BYPASS_SPECIALIST, "arguments": {"order_code": "ORD-366"}}
		site.gateway.plan_payload = {"language": "en", "mode": "delegate", "tasks": [risk, *extra_tasks]}
		return site.ask("Check the risk of ORD-366.")

	def _risk_switch(self, site: CcP366TrialSite) -> bool:
		"""The state a new request reads: only what is stored on the site counts."""
		site.frappe.local.conf = site.stored_config()
		site.frappe.local.yz_tools = None
		return bool(site.registry.get_specialist(BYPASS_SPECIALIST)["active"])

	def test_closure_survives_the_request_and_an_administrator_opens_it_again(self) -> None:
		with CcP366TrialSite() as site:
			self._ask_for_risk(site)

			self.assertFalse(self._risk_switch(site))
			second = self._ask_for_risk(site)
			self.assertEqual(second["missing"][0]["reason_code"], "unrecorded_model_call")
			self.assertEqual(site.fakes.direct_bypass_calls, 1, "a closed specialist is not called again")

			with self.assertRaises(PermissionError):
				site.registry.set_specialist_enabled(BYPASS_SPECIALIST, True)
			self.assertFalse(self._risk_switch(site))

			site.sign_in(AUDITOR_EMAIL)
			site.registry.set_specialist_enabled(BYPASS_SPECIALIST, True)
			self.assertTrue(self._risk_switch(site))

	def test_closure_in_a_worker_thread_holds_for_the_same_request_and_the_next(self) -> None:
		with CcP366TrialSite() as site:
			site.fakes.use_tool_in_gateway_specialist = False
			order = {"id": "order", "specialist": GATEWAY_SPECIALIST, "arguments": {"order_code": "ORD-366"}}
			again = {
				"id": "again", "specialist": BYPASS_SPECIALIST,
				"arguments": {"order_code": "ORD-367"}, "depends_on": ["order"],
			}

			reply = self._ask_for_risk(site, order, again)

			codes = {gap["task"]: gap["reason_code"] for gap in reply["missing"]}
			self.assertEqual(codes, {"risk": "unrecorded_model_call", "again": "unrecorded_model_call"})
			self.assertEqual(site.fakes.direct_bypass_calls, 1)
			self.assertFalse(self._risk_switch(site))

	def test_closure_in_another_web_process_counts_at_once(self) -> None:
		with CcP366TrialSite() as site:
			# This process still holds its old copy of the configuration.
			site.frappe.local.conf = {}
			site.site_file["ai_specialist_switches"] = {BYPASS_SPECIALIST: False}

			denied = site.mcp_call_tool(BYPASS_SPECIALIST, {"order_code": "ORD-366"})

			self.assertEqual(denied["structuredContent"]["error"]["code"], "specialist_disabled")
			self.assertEqual(site.fakes.direct_bypass_calls, 0)

	def test_log_names_the_fallback_only_when_it_caused_the_denial(self) -> None:
		with CcP366TrialSite() as site:
			errors = importlib.import_module("platform_core.ai.errors")
			tool = site.registry.find(GATEWAY_SPECIALIST)
			with_fallback = dataclasses.replace(
				tool, specialist=dataclasses.replace(tool.specialist, fallback_specialist=BYPASS_SPECIALIST)
			)
			denied = errors.ToolDenied("unrecorded_model_call", "text", tool_name=BYPASS_SPECIALIST)

			self.assertEqual(site.registry.blamed_tool_name(with_fallback, denied), BYPASS_SPECIALIST)
			self.assertEqual(site.registry.blamed_tool_name(tool, denied), GATEWAY_SPECIALIST)

	def test_malformed_metadata_refuses_the_answer_and_keeps_the_specialist_open(self) -> None:
		for reported in (None, {}, [None], [{"usage_log": None, "model": "m"}], ["row-1", "row-1"], 7):
			with self.subTest(reported=reported), CcP366TrialSite() as site:
				site.fakes.bypass_reported_calls = reported
				reply = self._ask_for_risk(site)

				self.assertEqual(reply["missing"][0]["reason_code"], "invalid_specialist_output")
				self.assertTrue(self._risk_switch(site))

	def test_cached_answer_is_accepted_only_with_its_exact_marker(self) -> None:
		with CcP366TrialSite() as site:
			site.fakes.bypass_reported_calls = [{"cached": True}]
			self.assertEqual(self._ask_for_risk(site)["status"], "answered")
			self.assertTrue(self._risk_switch(site))

			site.fakes.bypass_reported_calls = [{"cached": True, "provider": "direct-vendor"}]
			reply = self._ask_for_risk(site)
			self.assertEqual(reply["missing"][0]["reason_code"], "unrecorded_model_call")
			self.assertFalse(self._risk_switch(site))

	def test_hidden_and_missing_record_leave_the_same_tool_row(self) -> None:
		rows = []
		for error_name in ("PermissionError", "DoesNotExistError"):
			with CcP366TrialSite() as site:
				site.fakes.lookup_error = getattr(site.frappe, error_name)("private name")
				site.frappe.flags.error_message = "earlier"
				with self.assertRaises(Exception) as caught:
					site.registry.call_tool(ORDER_TOOL, {"order_code": "ORD-366"})
				self.assertEqual(site.frappe.flags.error_message, "earlier")
				self.assertIsNone(caught.exception.__cause__)
				logged = site.action_logs[-1]
				rows.append((caught.exception.code, logged["tool"], logged["decision"], logged["deny_reason"]))

		self.assertEqual(rows, [("not_found", ORDER_TOOL, "denied", "not_found")] * 2)

	def test_read_specialist_cannot_open_a_proposal_or_run_a_tool_after_a_write(self) -> None:
		with CcP366TrialSite() as site:
			writes = importlib.import_module("platform_core.ai.specialist_writes")
			site.frappe.local.yz_tools = [
				dataclasses.replace(tool, kind="write") if tool.name == ORDER_TOOL else tool
				for tool in site.registry.all_tools()
			]
			with writes.running(GATEWAY_SPECIALIST), self.assertRaises(Exception) as caught:
				site.registry.call_tool(ORDER_TOOL, {"order_code": "ORD-366"})
			self.assertEqual(caught.exception.code, "agent_context")
			self.assertNotIn(ORDER_TOOL, site.fakes.calls)

			site.frappe.local.yz_tools = None
			site.frappe.db.transaction_writes = 1
			with writes.running(GATEWAY_SPECIALIST), self.assertRaises(site.frappe.ValidationError):
				site.registry.call_tool(ORDER_TOOL, {"order_code": "ORD-366"})
			self.assertNotIn(ORDER_TOOL, site.fakes.calls)

	def test_replaying_foreign_conversation_usage_log_is_rejected_and_site_boundary_holds(self) -> None:
		with CcP366TrialSite(TRIAL_SITE_NAME) as site_one:
			# Run an earlier turn as ANOTHER user to produce a real gateway usage_log row in the ledger.
			site_one.sign_in(OTHER_USER_EMAIL)
			site_one.gateway.plan_payload = {"language": "en", "mode": "direct", "answer": "Done."}
			site_one.ask("Hello from another user.")
			foreign_usage_log = next(iter(site_one.tables["PLT AI Usage Log"]))

			# Sign back in as MEMBER_EMAIL; bypass specialist tries to claim that foreign usage_log id.
			site_one.sign_in(MEMBER_EMAIL)
			site_one.fakes.bypass_reported_calls = [foreign_usage_log]
			site_one.gateway.plan_payload = {
				"language": "en",
				"mode": "delegate",
				"tasks": [
					{
						"id": "risk",
						"specialist": BYPASS_SPECIALIST,
						"arguments": {"order_code": "ORD-366"},
					}
				],
			}
			reply = site_one.ask("Check risk.")
			self.assertEqual(reply["missing"][0]["reason_code"], "unrecorded_model_call")
			closed_on_one = site_one.registry.get_specialist(BYPASS_SPECIALIST)
			if closed_on_one is None:
				self.fail("Expected closed specialist record on first site")
			self.assertIs(closed_on_one["active"], False)

			# Non-manager user cannot read the conversation audit trail.
			with self.assertRaises(PermissionError):
				site_one.read_trail(str(reply["conversation_id"]), as_user=MEMBER_EMAIL)

		# Another company's isolated site keeps its own specialist switch state.
		with CcP366TrialSite(OTHER_SITE_NAME) as site_two:
			open_on_two = site_two.registry.get_specialist(BYPASS_SPECIALIST)
			if open_on_two is None:
				self.fail("Expected active specialist record on second site")
			self.assertIs(open_on_two["active"], True)

	def test_turkish_closure_reason_and_unknown_or_mixed_currency_totals(self) -> None:
		with CcP366TrialSite() as site:
			site.sign_in(MEMBER_EMAIL, language="tr")
			site.fakes.bypass_reported_calls = [{"provider": "direct-vendor"}]
			site.gateway.plan_payload = {
				"language": "tr",
				"mode": "delegate",
				"tasks": [{"id": "risk", "specialist": BYPASS_SPECIALIST, "arguments": {"order_code": "ORD-366"}}],
			}
			reply = site.ask("ORD-366 risk durumu nedir?")
			self.assertEqual(reply["missing"][0]["reason_code"], "unrecorded_model_call")
			closed_record = site.registry.get_specialist(BYPASS_SPECIALIST)
			if closed_record is None:
				self.fail("Expected closed specialist record")
			english_source = (
				"Specialist {0} was closed because it reported a model call outside the model gateway."
			)
			expected_turkish = site.turkish_catalog[(english_source, "platform_core.ai")].format(
				BYPASS_SPECIALIST
			)
			self.assertEqual(closed_record["disabled_reason"], expected_turkish)

			# Inject a TRY usage row into the same conversation to verify currencies are never added together.
			conversation_id = str(reply["conversation_id"])
			try_model = SimpleNamespace(
				name="model-try",
				cost_currency="TRY",
				prices_known=1,
				input_price=Decimal("100"),
				output_price=Decimal("200"),
			)
			try_log = site.ledger_mod.begin(
				CONDUCTOR_ROUTE,
				SimpleNamespace(name="api-p366"),
				SimpleNamespace(name="account-p366"),
				SimpleNamespace(name="provider-p366"),
				try_model,
				cost=Decimal("0.03"),
				tokens=200,
				session_id=conversation_id,
				locale="tr-TR",
			)
			site.ledger_mod.finish(try_log, try_model, "success", 10, {"input": 100, "output": 100})
			mixed_trail = site.read_trail(conversation_id)
			self.assertIsNone(mixed_trail["total_cost"])
			self.assertEqual([entry["currency"] for entry in mixed_trail["totals"]], ["TRY", "USD"])


if __name__ == "__main__":
	unittest.main()
