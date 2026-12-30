# SPDX-License-Identifier: MIT
"""CC-P396 (1/4, CC-P767): HUF registers as a pinned AGPL-3.0 HTTP specialist and degrades cleanly when down."""

from __future__ import annotations

import ast
import importlib
import importlib.util
import io
import json
import sys
import unittest
from http.client import BadStatusLine, RemoteDisconnected
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import URLError

APP_ROOT = Path(__file__).resolve().parents[3]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

TRIAL_SITE = "cc-p396.example.test"
CUSTOMER_SITE = "customer.example.test"
HUF_URL = "https://huf.cc-p396.example.test"
HUF_HOOK = "platform_core.ai.huf_specialist.declare"
TURKISH_MESSAGE = "ITEM-396 stok ve onay ak\u0131\u015f\u0131 durumu nedir?"
OK_REPLY = {"run_id": "run-1", "status": "completed", "output_text": "Ready"}
# Made-up personal values: a TCKN, a mobile number and an IBAN.
RAW_PII = ("10000000146", "0532 123 45 67", "TR33 0006 1005 1978 6457 8413 26")


def _load_p364():
	if (loaded := sys.modules.get("platform_core.tests.test_cc_p364")) is not None:
		return loaded
	spec = importlib.util.spec_from_file_location(
		"platform_core.tests.test_cc_p364", APP_ROOT / "platform_core" / "tests" / "test_cc_p364.py"
	)
	loaded = importlib.util.module_from_spec(spec)
	sys.modules[spec.name] = loaded
	spec.loader.exec_module(loaded)
	return loaded


class FakeHufOpener:
	def __init__(self, reply_body: object = None) -> None:
		# A dict is sent as JSON, bytes as they are, an exception is raised. None means HUF is closed.
		self.reply_body = reply_body
		self.requests: list[dict[str, str]] = []
		self.on_open = lambda: None

	def open(self, request, timeout=None):
		headers = {key.lower(): header_val for key, header_val in request.header_items()}
		self.requests.append(
			{
				"url": request.full_url,
				"auth": headers.get("authorization", ""),
				"timeout": str(timeout),
				"body": request.data.decode("utf-8"),
			}
		)
		self.on_open()
		if self.reply_body is None:
			raise URLError(ConnectionRefusedError("HUF trial service is closed"))
		if isinstance(self.reply_body, BaseException):
			raise self.reply_body
		raw = self.reply_body if isinstance(self.reply_body, bytes) else json.dumps(self.reply_body).encode()
		stream = io.BytesIO(raw)
		stream.status = 200  # type: ignore[attr-defined]
		return stream


def _trial_record(**overrides: object) -> dict[str, object]:
	return {
		"site": TRIAL_SITE,
		"service_url": HUF_URL,
		"version": "1.0.0-beta.13",
		"license": "AGPL-3.0",
		"source_url": "https://github.com/tridz-dev/huf",
		"workflows": ["flow_a", "approval_flow"],
		**overrides,
	}


class CcP396TrialSite:
	def __init__(
		self, *, site_name: str = TRIAL_SITE, trial_settings: object = None, reply_body=None
	) -> None:
		self.site_name = site_name
		self.trial_settings = _trial_record() if trial_settings is None else trial_settings
		self.opener = FakeHufOpener(reply_body)
		self.p364 = None
		self.inner = None
		self.huf = None
		# Every module the trial site loads or fakes is dropped on exit, so later tests import the real ones.
		self._modules = patch.dict(sys.modules)

	def __enter__(self):
		self._modules.start()
		try:
			self.p364 = _load_p364()
			self.inner = self.p364.CcP364TrialSite()
			self.inner.site_name = self.site_name
			site = self.inner.__enter__()
		except BaseException:
			self._modules.stop()
			raise
		site.conf["huf_trial"] = self.trial_settings
		self.huf = importlib.import_module("platform_core.ai.huf_specialist")
		site._stack.enter_context(patch.object(self.huf, "_DEFAULT_OPENER", self.opener))
		site.add_declaration(self.huf.declare()[0])
		return self

	def __exit__(self, exc_type, exc_val, exc_tb) -> None:
		try:
			self.inner.__exit__(exc_type, exc_val, exc_tb)
		finally:
			self._modules.stop()


class TokenCache:
	"""Dict cache for agent token records only; other keys keep the base site's empty cache."""

	def __init__(self, base_cache) -> None:
		self.base, self.records = base_cache, {}

	def __getattr__(self, name):
		return getattr(self.base, name)

	def set_value(self, key, cached_record, **_options):
		if key.startswith("yz_agent_token:"):
			self.records[key] = cached_record

	def get_value(self, key, **_options):
		return self.records.get(key)

	def delete_value(self, key):
		self.records.pop(key, None)


def _workflow_plan(p364) -> dict[str, object]:
	return {
		"language": "tr",
		"mode": "delegate",
		"tasks": [
			{"id": "stock", "specialist": p364.STOCK, "arguments": {"item_code": "ITEM-396"}},
			{
				"id": "workflow",
				"specialist": "plt_huf_workflow",
				"arguments": {"workflow_id": "approval_flow", "prompt": "Start approval check"},
			},
		],
	}


class HufSpecialistTests(unittest.TestCase):
	def test_hook_registers_pinned_agpl_http_specialist_on_trial_site_only(self) -> None:
		hooks_tree = ast.parse((APP_ROOT / "platform_core" / "hooks.py").read_text(encoding="utf-8"))
		hook_lists = [
			ast.literal_eval(node.value)
			for node in hooks_tree.body
			if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "ai_tools"
		]
		self.assertEqual(len(hook_lists), 1)
		self.assertIn(HUF_HOOK, hook_lists[0])

		with CcP396TrialSite(
			reply_body={"run_id": "run-1", "status": "completed", "output_text": "Ready"}
		) as trial:
			record = trial.inner.registry.get_specialist("plt_huf_workflow")
			self.assertEqual(
				(
					record["connection_type"],
					record["identity_propagation"],
					record["version"],
					record["license"],
				),
				("http", "agent_token", "1.0.0-beta.13", "AGPL-3.0"),
			)
			self.assertEqual(record["data_destination"], f"{HUF_URL}/huf/api/v1/responses")
			self.assertTrue(record["active"])
			status = trial.huf.HufSpecialist().status()
			self.assertEqual(
				(status["open"], status["source_url"]), (True, "https://github.com/tridz-dev/huf")
			)
			# The running HUF version is not checked, so the status calls the version declared.
			self.assertEqual(
				(status["declared_version"], status["pinned_commit"]),
				("1.0.0-beta.13", "f579de2d310fe98c945c16c6fa8d15686001621e"),
			)
			self.assertNotIn("version", status)
			healthy = trial.inner.mcp_call_tool(
				"plt_huf_workflow", {"workflow_id": "flow_a", "prompt": "Check"}
			)
			self.assertFalse(healthy["isError"])
			self.assertEqual(healthy["structuredContent"]["run_id"], "run-1")

		for site_name, bad in (
			(CUSTOMER_SITE, _trial_record()),
			(TRIAL_SITE, _trial_record(version="^1.0.0")),
			(TRIAL_SITE, _trial_record(version="1.0.0-beta.14")),
			(TRIAL_SITE, _trial_record(license="MIT")),
			(TRIAL_SITE, _trial_record(service_url="http://huf.cc-p396.example.test")),
			(TRIAL_SITE, _trial_record(source_url="https://example.test/other.git")),
		):
			with (
				self.subTest(site=site_name, bad=bad),
				CcP396TrialSite(site_name=site_name, trial_settings=bad) as closed,
			):
				inactive = closed.inner.registry.get_specialist("plt_huf_workflow")
				self.assertEqual(
					(inactive["active"], inactive["disabled_code"]), (False, "specialist_disabled")
				)

	def test_closed_huf_returns_specialist_error_and_conductor_answers_partial(self) -> None:
		with CcP396TrialSite() as trial:
			site = trial.inner
			mcp_reply = site.mcp_call_tool(
				"plt_huf_workflow", {"workflow_id": "approval_flow", "prompt": "Run"}
			)
			self.assertTrue(mcp_reply["isError"])
			self.assertEqual(mcp_reply["structuredContent"]["error"]["code"], "specialist_error")
			self.assertEqual(trial.opener.requests[0]["url"], f"{HUF_URL}/huf/api/v1/responses")
			self.assertTrue(trial.opener.requests[0]["auth"].startswith("Bearer fsat_"))

			trial.opener.requests.clear()
			site.sign_in(trial.p364.MEMBER_EMAIL, language="tr")
			site.model.plan = _workflow_plan(trial.p364)
			reply = site.ask(TURKISH_MESSAGE)
			self.assertEqual(reply["status"], "partial")
			self.assertEqual(len(trial.opener.requests), 2)
			self.assertTrue(reply["answer"].startswith("Answer (tr): stock=12 in stock"))
			note_key = (
				"Task {0} could not be completed because specialist {1} is not available.",
				"platform_core.ai",
			)
			expected_note = site.turkish_catalog[note_key].format("workflow", "plt_huf_workflow")
			self.assertIn(expected_note, reply["answer"])
			self.assertEqual(
				reply["missing"],
				[
					{
						"task": "workflow",
						"specialist": "plt_huf_workflow",
						"reason_code": "specialist_error",
						"message": expected_note,
					}
				],
			)

	def test_prompt_leaves_masked(self) -> None:
		with CcP396TrialSite(reply_body=OK_REPLY) as trial:
			prompt = "Approve the refund for TCKN {0}, phone {1}, IBAN {2}".format(*RAW_PII)
			reply = trial.inner.mcp_call_tool("plt_huf_workflow", {"workflow_id": "flow_a", "prompt": prompt})
			self.assertFalse(reply["isError"])
			sent = trial.opener.requests[0]["body"]
			for raw_value in RAW_PII:
				self.assertNotIn(raw_value, sent)
			self.assertEqual(json.loads(sent)["input"].count("[REDACTED]"), 3)

	def test_huf_token_is_its_own_logged_deleted_and_refused_by_mcp(self) -> None:
		with CcP396TrialSite(reply_body=OK_REPLY) as trial:
			frappe, agent_token = trial.inner.frappe, sys.modules["platform_core.ai.agent_token"]
			cache = TokenCache(frappe.cache)
			seen: list[dict[str, object]] = []
			trial.opener.on_open = lambda: seen.append(dict(cache.records))
			with patch.object(frappe, "cache", cache):
				reply = trial.inner.mcp_call_tool(
					"plt_huf_workflow", {"workflow_id": "flow_a", "prompt": "Go"}
				)
				self.assertFalse(reply["isError"])
				token = trial.opener.requests[0]["auth"].removeprefix("Bearer ")
				(record,) = seen[0].values()
				self.assertEqual(
					(record["audience"], record["sid"]), ("specialist:huf_workflow", "cc-p363-session")
				)
				self.assertEqual(cache.records, {})
				issued = [
					row for row in trial.inner.action_logs if row.get("tool") == "issue_specialist_token"
				]
				self.assertEqual([row["decision"] for row in issued], ["allowed"])
				self.assertNotIn(token, json.dumps(trial.inner.action_logs, default=str))

				# MCP refuses the HUF token even when the site audience is set to the same value.
				cache.records[agent_token._key(token)] = record
				trial.inner.conf["ai_agent_audience"] = "specialist:huf_workflow"
				frappe.request = SimpleNamespace(path=agent_token.MCP_PATH, args={}, cookies={})
				frappe.local.form_dict = frappe.form_dict = {}
				with patch.object(frappe, "get_request_header", lambda *_a: f"Bearer {token}"):
					agent_token.authenticate_request()
				self.assertIsNone(getattr(frappe.local, "yz_agent", None))
				self.assertEqual(trial.inner.action_logs[-1]["deny_reason"], "wrong_audience")

				# The token of an active agent is never passed on and no new one is made for it.
				trial.opener.requests.clear()
				frappe.local.yz_agent = {
					"token": agent_token.PREFIX + "existing",
					"user": trial.p364.MEMBER_EMAIL,
				}
				with self.assertRaises(trial.huf.ToolDenied) as denied:
					trial.huf.run_workflow("flow_a", "Go")
				self.assertEqual(
					(denied.exception.code, trial.opener.requests), ("identity_not_propagated", [])
				)

	def test_parallel_reads_keep_the_real_session_id(self) -> None:
		with CcP396TrialSite() as trial:
			session = SimpleNamespace(user=trial.p364.MEMBER_EMAIL, sid="real-sid")
			framework = SimpleNamespace(local=SimpleNamespace(site=TRIAL_SITE), session=session)
			framework.init = framework.connect = framework.destroy = lambda *_a, **_k: None

			def set_user(user):
				# Frappe's `set_user` makes the user name the session ID.
				framework.session = SimpleNamespace(user=user, sid=user)

			framework.set_user = set_user
			runner = trial.inner.conductor.SiteParallelRunner(site_framework=framework)
			outcomes = runner.run_all([lambda: framework.session.sid, lambda: framework.session.sid])
			self.assertEqual(outcomes, [(True, "real-sid"), (True, "real-sid")])

	def test_unclear_huf_outcome_is_not_repeated(self) -> None:
		for unclear in (
			TimeoutError("timed out"),
			URLError(TimeoutError("timed out")),
			RemoteDisconnected("gone"),
		):
			with self.subTest(error=type(unclear).__name__), CcP396TrialSite(reply_body=unclear) as trial:
				trial.inner.sign_in(trial.p364.MEMBER_EMAIL, language="tr")
				trial.inner.model.plan = _workflow_plan(trial.p364)
				reply = trial.inner.ask(TURKISH_MESSAGE)
				self.assertEqual(reply["status"], "partial")
				self.assertEqual(len(trial.opener.requests), 1)
				self.assertEqual(reply["missing"][0]["reason_code"], "specialist_result_unknown")

	def test_bad_http_and_deep_json_replies_are_reported(self) -> None:
		deep_json = b"[" * 100_000 + b"]" * 100_000
		for bad_reply in (BadStatusLine("HXXP/9"), deep_json, b"not json", {"run_id": "run-1"}):
			with self.subTest(reply=str(bad_reply)[:20]), CcP396TrialSite(reply_body=bad_reply) as trial:
				reply = trial.inner.mcp_call_tool(
					"plt_huf_workflow", {"workflow_id": "flow_a", "prompt": "Go"}
				)
				self.assertTrue(reply["isError"])
				self.assertEqual(reply["structuredContent"]["error"]["code"], "specialist_result_unknown")

	def test_only_listed_workflows_run(self) -> None:
		for workflows, workflow_id in (([], "flow_a"), (None, "flow_a"), (["flow_a"], "other_flow")):
			record = _trial_record(workflows=workflows)
			with (
				self.subTest(workflows=workflows),
				CcP396TrialSite(trial_settings=record, reply_body=OK_REPLY) as trial,
			):
				reply = trial.inner.mcp_call_tool(
					"plt_huf_workflow", {"workflow_id": workflow_id, "prompt": "Go"}
				)
				self.assertTrue(reply["isError"])
				self.assertEqual(reply["structuredContent"]["error"]["code"], "permission")
				self.assertEqual(trial.opener.requests, [])

	def test_trial_site_restores_every_module_it_loads_or_fakes(self) -> None:
		with patch.dict(sys.modules):
			for loaded_name in ("platform_core.tests.test_cc_p364", "platform_core.ai.huf_specialist"):
				sys.modules.pop(loaded_name, None)
			before = dict(sys.modules)
			with CcP396TrialSite():
				self.assertIsNot(
					sys.modules.get("platform_core.ai.errors"), before.get("platform_core.ai.errors")
				)
			leaked = sorted(name for name in sys.modules if name not in before)
			replaced = sorted(name for name in before if sys.modules.get(name) is not before[name])
			self.assertEqual((leaked, replaced), ([], []))


if __name__ == "__main__":
	unittest.main()
