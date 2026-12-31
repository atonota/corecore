# SPDX-License-Identifier: MIT
"""CC-P377: try Ask ALYF as a read-only ERPNext specialist behind the model gateway.

Expected behaviour comes from task CC-P377:

- Ask ALYF is installed as a separate app with a pinned version on its own trial site.
  Its license (AGPL-3.0) and source address are kept in the trial record.
- Ask ALYF speaks only the Responses format. Its calls go through the Responses translator of
  the model gateway. Only the read-only mode can be opened. The write mode never opens.
- If the connection cannot be made, the specialist stays closed and the reason is given.
- CC-P377-A: Ask ALYF wants to change a record. The request is refused.
- CC-P377-B: a model call is made. The call appears in the gateway record
  (`PLT AI Usage Log`). If it does not appear, the specialist is closed.

Each test builds its own in-memory `cc-p377` trial site with a fake model and a fake gateway
record. No request leaves the process. The calls enter through the product entry point
`platform_core.ai.ask_alyf_trial.AskAlyfTrial.complete`, which a separate app calls in process.
"""

from __future__ import annotations

import copy
import importlib
import importlib.util
import sys
import types
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[3]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
TRIAL_SITE = "cc-p377.example.test"
OTHER_SITE = "customer.example.test"
MEMBER = "member@cc-p377.example.test"
ROUTE = "cc-p377-route"
PINNED_VERSION = "1.4.2"
SOURCE_URL = "https://source.example.test/ask-alyf.git"
TRIAL_SETTINGS = {
	"site": TRIAL_SITE,
	"app": "ask_alyf",
	"version": PINNED_VERSION,
	"source_url": SOURCE_URL,
	"license": "AGPL-3.0",
	"mode": "read_only",
	"route": ROUTE,
}
PRODUCT_MODULES = (
	"platform_core.model_gateway.policy",
	"platform_core.model_gateway.responses_bridge",
	"platform_core.ai.ask_alyf_trial",
)


def _frappe_stand_in() -> types.ModuleType:
	stand_in = types.ModuleType("frappe")
	stand_in._ = lambda text, context=None: text
	stand_in.session = SimpleNamespace(user=MEMBER)
	stand_in.local = SimpleNamespace(site=TRIAL_SITE)
	stand_in.conf = {}
	return stand_in


class FakeGatewayLog:
	"""In-memory `PLT AI Usage Log` of the trial site."""

	def __init__(self):
		self.rows: list[dict] = []
		self.clock = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)

	def now(self) -> datetime:
		self.clock += timedelta(seconds=1)
		return self.clock

	def add(self, route: str) -> str:
		name = f"usage-{len(self.rows) + 1}"
		self.rows.append({"name": name, "user": MEMBER, "route": route, "attempted_at": self.now()})
		return name

	def names_since(self, since: datetime) -> list[str]:
		return [row["name"] for row in self.rows if row["user"] == MEMBER and row["attempted_at"] >= since]


class FakeModelGateway:
	"""The gateway `complete` call with a fake model. It writes its record unless told not to."""

	def __init__(self, log: FakeGatewayLog, *, records_calls: bool = True, tool_calls=None):
		self.log = log
		self.records_calls = records_calls
		self.tool_calls = tool_calls or []
		self.calls: list[dict] = []

	def __call__(self, route, messages, tools=None, schema=None, limit=1024):
		self.calls.append({"route": route, "messages": copy.deepcopy(messages), "tools": tools, "limit": limit})
		if self.records_calls:
			self.log.add(route)
		return {
			"ai_generated": True,
			"disclosure_key": "ai_generated",
			"text": "Sales Invoice ACC-SINV-0001 is unpaid.",
			"tool_calls": copy.deepcopy(self.tool_calls),
			"usage": {"input": 21, "output": 9},
			"model": "fake-model",
			"api": "fake-api",
		}


class FakeSwitchStore:
	def __init__(self):
		self.overrides: dict[str, bool] = {}

	def get_override(self, specialist_name):
		return self.overrides.get(specialist_name)

	def set_override(self, specialist_name, enabled):
		self.overrides[specialist_name] = enabled


class TrialSite:
	"""One isolated `cc-p377` trial site with Ask ALYF installed as a separate app."""

	def __init__(self, test_case: unittest.TestCase, *, settings=None, installed=None, **gateway_options):
		self.modules = test_case.modules
		self.log = FakeGatewayLog()
		self.gateway = FakeModelGateway(self.log, **gateway_options)
		self.switches = FakeSwitchStore()
		self.settings = dict(TRIAL_SETTINGS if settings is None else settings)
		self.installed = {"frappe": "16.0.0", "erpnext": "16.0.0", "ask_alyf": PINNED_VERSION}
		if installed is not None:
			self.installed = installed
		self.site = TRIAL_SITE

	def trial(self):
		module = self.modules["platform_core.ai.ask_alyf_trial"]
		# Stands in for `model_gateway.api.complete_responses`: the real translator in front of
		# the fake gateway, always in read-only mode with Ask ALYF's explicit tool allowlist.
		translator = self.modules["platform_core.model_gateway.responses_bridge"].ResponsesTranslator(
			self.gateway,
			read_only=True,
			allowed_tools=module.ASK_ALYF_READ_TOOLS,
		)
		return module.AskAlyfTrial(
			settings_reader=lambda: self.settings,
			site_reader=lambda: self.site,
			app_version_reader=self.installed.get,
			responses_client=translator.complete,
			usage_reader=self.log.names_since,
			clock=self.log.now,
			switch_store=self.switches,
		)


def responses_body(*, tools=None, question="Which sales invoices of Demo Ltd are unpaid?"):
	body = {
		"model": "ask-alyf-default",
		"instructions": "You answer questions about ERPNext records.",
		"input": [{"role": "user", "content": [{"type": "input_text", "text": question}]}],
		"max_output_tokens": 256,
	}
	if tools is not None:
		body["tools"] = tools
	return body


def function_tool(name):
	return {
		"type": "function",
		"name": name,
		"description": f"{name} on an ERPNext document",
		"parameters": {"type": "object", "properties": {"doctype": {"type": "string"}}},
	}


class AskAlyfTrialTestCase(unittest.TestCase):
	def setUp(self):
		stand_ins = {} if REAL_FRAPPE else {"frappe": _frappe_stand_in()}
		self.enterContext(patch.dict(sys.modules, stand_ins))
		for module_name in PRODUCT_MODULES:
			sys.modules.pop(module_name, None)
		self.modules = {name: importlib.import_module(name) for name in PRODUCT_MODULES}
		self.denied = self.modules["platform_core.model_gateway.policy"].Denied
		trial_module = self.modules["platform_core.ai.ask_alyf_trial"]
		self.closed = trial_module.TrialClosed
		self.specialist = trial_module.SPECIALIST_NAME


class RecordChangeIsRefused(AskAlyfTrialTestCase):
	"""CC-P377-A: Ask ALYF wants to change a record. The request is refused."""

	def test_cc_p377_a_record_change_is_refused(self):
		site = TrialSite(self)
		with self.assertRaises(self.denied) as offered:
			site.trial().complete(responses_body(tools=[function_tool("get_list"), function_tool("set_value")]))
		self.assertEqual((offered.exception.status, offered.exception.code), (403, "read_only_mode"))
		# The refused request never reaches the model and leaves no gateway record.
		self.assertEqual(site.gateway.calls, [])
		self.assertEqual(site.log.rows, [])

		changing_model = TrialSite(
			self,
			tool_calls=[{"id": "call-1", "name": "update_document", "arguments": {"doctype": "Sales Invoice"}}],
		)
		with self.assertRaises(self.denied) as answered:
			changing_model.trial().complete(responses_body(tools=[function_tool("get_document")]))
		self.assertEqual((answered.exception.status, answered.exception.code), (403, "read_only_mode"))

		write_mode = TrialSite(self, settings={**TRIAL_SETTINGS, "mode": "read_write"})
		with self.assertRaises(self.closed) as closed:
			write_mode.trial().complete(responses_body())
		self.assertEqual(closed.exception.code, "write_mode_not_allowed")
		self.assertEqual(write_mode.gateway.calls, [])
		self.assertIs(write_mode.switches.overrides[self.specialist], False)

	def test_read_tool_call_passes_in_responses_format(self):
		site = TrialSite(
			self,
			tool_calls=[{"id": "call-7", "name": "get_list", "arguments": {"doctype": "Sales Invoice"}}],
		)
		answer = site.trial().complete(responses_body(tools=[function_tool("get_list")]))
		calls = [output_entry for output_entry in answer["output"] if output_entry["type"] == "function_call"]
		self.assertEqual([(call["call_id"], call["name"]) for call in calls], [("call-7", "get_list")])
		self.assertEqual(calls[0]["arguments"], '{"doctype": "Sales Invoice"}')
		self.assertEqual(
			site.gateway.calls[0]["tools"],
			[
				{
					"name": "get_list",
					"description": "get_list on an ERPNext document",
					"parameters": {"type": "object", "properties": {"doctype": {"type": "string"}}},
				}
			],
		)

	def test_get_prefixed_tool_that_writes_data_is_refused(self):
		for misleading_name in ("get_or_create_customer", "get_and_set_value"):
			with self.subTest(offered=misleading_name):
				site = TrialSite(self)
				with self.assertRaises(self.denied) as offered:
					site.trial().complete(responses_body(tools=[function_tool(misleading_name)]))
				self.assertEqual((offered.exception.status, offered.exception.code), (403, "read_only_mode"))
				self.assertEqual(site.gateway.calls, [])
				self.assertEqual(site.log.rows, [])

		write_declarations = (
			{"annotations": {"readOnlyHint": False}},
			{"annotations": {"destructiveHint": True}},
			{"read_only": False},
			{"kind": "write"},
			{"destructive": True},
		)
		for declaration in write_declarations:
			with self.subTest(declaration=declaration):
				site = TrialSite(self)
				disguised_tool = {**function_tool("get_list"), **declaration}
				with self.assertRaises(self.denied) as disguised:
					site.trial().complete(responses_body(tools=[disguised_tool]))
				self.assertEqual((disguised.exception.status, disguised.exception.code), (403, "read_only_mode"))
				self.assertEqual(site.gateway.calls, [])
				self.assertEqual(site.log.rows, [])

		changing_get_model = TrialSite(
			self,
			tool_calls=[
				{
					"id": "call-2",
					"name": "get_or_create_customer",
					"arguments": {"customer_name": "Demo Ltd"},
				}
			],
		)
		with self.assertRaises(self.denied) as answered:
			changing_get_model.trial().complete(responses_body(tools=[function_tool("get_document")]))
		self.assertEqual((answered.exception.status, answered.exception.code), (403, "read_only_mode"))

		replayed_site = TrialSite(self)
		replayed_body = responses_body()
		replayed_body["input"] = [
			{
				"type": "function_call",
				"call_id": "call-3",
				"name": "get_or_create_customer",
				"arguments": '{"customer_name": "Demo Ltd"}',
			},
			{"type": "function_call_output", "call_id": "call-3", "output": '{"name": "CUST-0001"}'},
		]
		with self.assertRaises(self.denied) as replayed:
			replayed_site.trial().complete(replayed_body)
		self.assertEqual((replayed.exception.status, replayed.exception.code), (403, "read_only_mode"))
		self.assertEqual(replayed_site.gateway.calls, [])

		forced_choice_site = TrialSite(self)
		forced_choice_body = responses_body(tools=[function_tool("get_list")])
		forced_choice_body["tool_choice"] = {"type": "function", "name": "get_or_create_customer"}
		with self.assertRaises(self.denied) as forced:
			forced_choice_site.trial().complete(forced_choice_body)
		self.assertEqual((forced.exception.status, forced.exception.code), (403, "read_only_mode"))
		self.assertEqual(forced_choice_site.gateway.calls, [])

	def test_only_explicitly_allowlisted_tools_are_accepted(self):
		unlisted_names = (
			"fetch_invoices",
			"lookup_customer",
			"describe_table",
			"read_server_file",
			"count_and_archive",
			"run_read_only_sql",
		)
		for unlisted_name in unlisted_names:
			with self.subTest(unlisted=unlisted_name):
				site = TrialSite(self)
				with self.assertRaises(self.denied) as refused:
					site.trial().complete(responses_body(tools=[function_tool(unlisted_name)]))
				self.assertEqual((refused.exception.status, refused.exception.code), (403, "read_only_mode"))
				self.assertEqual(site.gateway.calls, [])

		unoffered_call_site = TrialSite(
			self,
			tool_calls=[{"id": "call-8", "name": "get_list", "arguments": {"doctype": "Sales Invoice"}}],
		)
		with self.assertRaises(self.denied) as unoffered:
			unoffered_call_site.trial().complete(responses_body(tools=[function_tool("get_document")]))
		self.assertEqual((unoffered.exception.status, unoffered.exception.code), (403, "read_only_mode"))

		bridge = self.modules["platform_core.model_gateway.responses_bridge"]
		trial_module = self.modules["platform_core.ai.ask_alyf_trial"]
		self.assertTrue(trial_module.ASK_ALYF_READ_TOOLS)
		self.assertLessEqual(trial_module.ASK_ALYF_READ_TOOLS, bridge.ALLOWED_READ_TOOLS)

		narrowed_site = TrialSite(self)
		narrowed = bridge.ResponsesTranslator(
			narrowed_site.gateway,
			read_only=True,
			allowed_tools=("get_list",),
		)
		narrowed.complete(ROUTE, responses_body(tools=[function_tool("get_list")]))
		with self.assertRaises(self.denied) as narrowed_refusal:
			narrowed.complete(ROUTE, responses_body(tools=[function_tool("get_document")]))
		self.assertEqual(
			(narrowed_refusal.exception.status, narrowed_refusal.exception.code),
			(403, "read_only_mode"),
		)
		with self.assertRaises(ValueError):
			bridge.ResponsesTranslator(
				narrowed_site.gateway,
				read_only=True,
				allowed_tools=("get_or_create_customer",),
			)

	def test_in_process_complete_entry_point_enforces_allowlist_and_records_call(self):
		site = TrialSite(
			self,
			tool_calls=[{"id": "call-9", "name": "get_list", "arguments": {"doctype": "Sales Invoice"}}],
		)
		trial_module = self.modules["platform_core.ai.ask_alyf_trial"]
		bridge = self.modules["platform_core.model_gateway.responses_bridge"]
		frappe_module = sys.modules["frappe"]
		frappe_utils = types.ModuleType("frappe.utils")
		frappe_utils.now_datetime = site.log.now
		fake_ask_alyf = types.ModuleType("ask_alyf")
		fake_ask_alyf.__version__ = PINNED_VERSION
		fake_gateway_api = types.ModuleType("platform_core.model_gateway.api")
		fake_gateway_api.ALLOWED_READ_TOOLS = bridge.ALLOWED_READ_TOOLS
		fake_gateway_api.recorded_calls_since = site.log.names_since
		cached_answer = None

		def complete_responses(route, body, *, read_only=True, allowed_tools=None, require_new_usage=False):
			nonlocal cached_answer
			if not require_new_usage and cached_answer is not None:
				return copy.deepcopy(cached_answer)
			answer = bridge.ResponsesTranslator(
				site.gateway,
				read_only=read_only,
				allowed_tools=allowed_tools,
			).complete(route, body)
			if not require_new_usage:
				cached_answer = copy.deepcopy(answer)
			return answer

		fake_gateway_api.complete_responses = complete_responses
		with (
			patch.object(frappe_module, "conf", {trial_module.TRIAL_CONFIG_KEY: dict(TRIAL_SETTINGS)}, create=True),
			patch.object(frappe_module, "local", SimpleNamespace(site=TRIAL_SITE), create=True),
			patch.object(
				frappe_module,
				"get_installed_apps",
				return_value=["frappe", "erpnext", "ask_alyf"],
				create=True,
			),
			patch.dict(
				sys.modules,
				{
					"frappe.utils": frappe_utils,
					"ask_alyf": fake_ask_alyf,
					"platform_core.model_gateway.api": fake_gateway_api,
				},
			),
			patch.object(trial_module, "_site_switch_store", return_value=site.switches),
		):
			with self.assertRaises(self.denied) as refused:
				trial_module.complete(responses_body(tools=[function_tool("get_or_create_customer")]))
			self.assertEqual((refused.exception.status, refused.exception.code), (403, "read_only_mode"))
			self.assertEqual(site.gateway.calls, [])

			for expected_log in ("usage-1", "usage-2"):
				answer = trial_module.complete(responses_body(tools=[function_tool("get_list")]))
				self.assertEqual(answer["metadata"]["gateway_log"], [expected_log])
			self.assertNotIn(self.specialist, site.switches.overrides)


class ModelCallIsRecorded(AskAlyfTrialTestCase):
	"""CC-P377-B: the model call appears in the gateway record, or the specialist closes."""

	def test_cc_p377_b_model_call_appears_in_gateway_log(self):
		site = TrialSite(self)
		answer = site.trial().complete(responses_body())
		self.assertEqual(answer["object"], "response")
		self.assertEqual(answer["status"], "completed")
		self.assertEqual(answer["output_text"], "Sales Invoice ACC-SINV-0001 is unpaid.")
		self.assertEqual(answer["usage"], {"input_tokens": 21, "output_tokens": 9, "total_tokens": 30})
		self.assertEqual(answer["metadata"]["gateway_log"], ["usage-1"])
		self.assertEqual([row["route"] for row in site.log.rows], [ROUTE])
		self.assertEqual(
			site.gateway.calls[0]["messages"],
			[
				{"role": "system", "content": "You answer questions about ERPNext records."},
				{"role": "user", "content": "Which sales invoices of Demo Ltd are unpaid?"},
			],
		)
		self.assertEqual(site.gateway.calls[0]["limit"], 256)
		self.assertNotIn(self.specialist, site.switches.overrides)

	def test_cc_p377_b_specialist_closes_when_call_is_missing_from_gateway_log(self):
		site = TrialSite(self, records_calls=False)
		with self.assertRaises(self.closed) as missing:
			site.trial().complete(responses_body())
		self.assertEqual(missing.exception.code, "gateway_record_missing")
		self.assertIs(site.switches.overrides[self.specialist], False)
		# The closed specialist stays closed: the next call does not reach the model.
		with self.assertRaises(self.closed) as again:
			site.trial().complete(responses_body())
		self.assertEqual(again.exception.code, "specialist_disabled")
		self.assertEqual(len(site.gateway.calls), 1)


class TrialStaysClosed(AskAlyfTrialTestCase):
	"""The trial opens only on its own site, with the pinned app and a recorded license."""

	def test_unreachable_app_keeps_the_specialist_closed(self):
		site = TrialSite(self, installed={"frappe": "16.0.0", "erpnext": "16.0.0"})
		status = site.trial().status()
		self.assertFalse(status["open"])
		self.assertEqual(status["code"], "connection_unavailable")
		with self.assertRaises(self.closed):
			site.trial().complete(responses_body())
		self.assertEqual(site.gateway.calls, [])
		self.assertIs(site.switches.overrides[self.specialist], False)

	def test_other_site_unpinned_version_or_missing_license_stays_closed(self):
		cases = (
			({}, {"site": OTHER_SITE}, "not_trial_site"),
			({"ask_alyf": "1.5.0"}, {}, "version_mismatch"),
			({}, {"version": "^1.4"}, "invalid_trial_settings"),
			({}, {"license": ""}, "invalid_trial_settings"),
			({}, {"source_url": "http://source.example.test/ask-alyf.git"}, "invalid_trial_settings"),
		)
		for installed_change, settings_change, code in cases:
			with self.subTest(code=code, settings=settings_change):
				site = TrialSite(self, settings={**TRIAL_SETTINGS, **settings_change})
				site.installed.update(installed_change)
				self.assertEqual(site.trial().status()["code"], code)
				with self.assertRaises(self.closed):
					site.trial().complete(responses_body())
				self.assertEqual(site.gateway.calls, [])

	def test_open_trial_records_license_source_and_version(self):
		status = TrialSite(self).trial().status()
		self.assertTrue(status["open"])
		self.assertEqual(
			(status["license"], status["source_url"], status["version"], status["mode"]),
			("AGPL-3.0", SOURCE_URL, PINNED_VERSION, "read_only"),
		)

	def test_guest_shared_account_and_other_user_log_are_refused(self):
		tool_denied = self.modules["platform_core.ai.ask_alyf_trial"].ToolDenied
		for disallowed_user in ("Guest", "Administrator", "", None):
			with self.subTest(user=disallowed_user):
				site = TrialSite(self)
				trial = self.modules["platform_core.ai.ask_alyf_trial"].AskAlyfTrial(
					settings_reader=lambda: site.settings,
					site_reader=lambda: site.site,
					user_reader=lambda current=disallowed_user: current,
					app_version_reader=site.installed.get,
					responses_client=site.gateway,
					usage_reader=site.log.names_since,
					clock=site.log.now,
					switch_store=site.switches,
				)
				with self.assertRaises(tool_denied) as denied:
					trial.complete(responses_body())
				self.assertEqual(denied.exception.code, "identity_not_propagated")
				self.assertEqual(site.gateway.calls, [])

		foreign_log_site = TrialSite(self, records_calls=False)
		foreign_log_site.log.rows.append(
			{
				"name": "usage-other",
				"user": "other@cc-p377.example.test",
				"route": ROUTE,
				"attempted_at": foreign_log_site.log.clock + timedelta(seconds=10),
			}
		)
		with self.assertRaises(self.closed) as missing:
			foreign_log_site.trial().complete(responses_body())
		self.assertEqual(missing.exception.code, "gateway_record_missing")
		self.assertIs(foreign_log_site.switches.overrides[self.specialist], False)


if __name__ == "__main__":
	unittest.main()
