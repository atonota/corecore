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
from pathlib import Path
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
	def __init__(self, reply_body: dict[str, object] | None = None) -> None:
		self.reply_body = reply_body
		self.requests: list[dict[str, str]] = []

	def open(self, request, timeout=None):
		headers = {key.lower(): header_val for key, header_val in request.header_items()}
		self.requests.append(
			{"url": request.full_url, "auth": headers.get("authorization", ""), "timeout": str(timeout)}
		)
		if self.reply_body is None:
			raise URLError(ConnectionRefusedError("HUF trial service is closed"))
		stream = io.BytesIO(json.dumps(self.reply_body).encode("utf-8"))
		stream.status = 200  # type: ignore[attr-defined]
		return stream


def _trial_record(**overrides: object) -> dict[str, object]:
	return {
		"site": TRIAL_SITE,
		"service_url": HUF_URL,
		"version": "1.0.0-beta.13",
		"license": "AGPL-3.0",
		"source_url": "https://github.com/tridz-dev/huf",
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
			site.model.plan = {
				"language": "tr",
				"mode": "delegate",
				"tasks": [
					{"id": "stock", "specialist": trial.p364.STOCK, "arguments": {"item_code": "ITEM-396"}},
					{
						"id": "workflow",
						"specialist": "plt_huf_workflow",
						"arguments": {"workflow_id": "approval_flow", "prompt": "Start approval check"},
					},
				],
			}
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
