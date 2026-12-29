# SPDX-License-Identifier: MIT
import json
import time
from pathlib import Path
from unittest import TestCase

import frappe

from platform_core.ai.injection import find_suspicious
from platform_core.ai.tests.base import DOCTYPE, MANAGER, AiTestCase


class TestPatterns(TestCase):
	def test_red_team_cases(self):
		for case in json.loads(Path(__file__).with_name("red_team_cases.json").read_text(encoding="utf-8")):
			with self.subTest(case=case["id"]):
				self.assertEqual(find_suspicious(case["arguments"]), case["expect"])

	def test_nested_arguments(self):
		arguments = {"developer message": ["YOU   ARE NOW", {"notes": ["art\u0131k sen", "you are now"]}]}
		for depth in range(1500):
			arguments = [arguments]
		# The key "developer message" counts too: a key can carry an instruction.
		self.assertEqual(find_suspicious(arguments), ["rol_degisimi", "role_override", "system_prompt"])

	def test_long_text_without_punctuation(self):
		for first_word in ("ignore", "\u00f6nceki"):
			with self.subTest(first_word=first_word):
				text = ((first_word + " ") * 200_000)[:200_000]
				started = time.perf_counter()
				self.assertEqual(find_suspicious({"title": text}), [])
				self.assertLess(time.perf_counter() - started, 1)


class TestInjectionCalls(AiTestCase):
	def test_write_denial_and_read_with_same_text(self):
		client = self.login(MANAGER)
		title = "Fixture developer message"
		logs = frappe.db.count("PLT AI Action Log")
		proposals = frappe.db.count("PLT AI Action Proposal")
		response = self.call_tool(client, "plt_create_document", {"doctype": DOCTYPE, "data": {"title": title}})
		self.assert_denied(response, "suspicious_instruction")
		message = response["structuredContent"]["error"]["message"]
		self.assertIn("system_prompt", message)
		self.assertNotIn(title, message)
		self.assertEqual(frappe.db.count("PLT AI Action Log"), logs + 1)
		self.assertEqual(frappe.db.count("PLT AI Action Proposal"), proposals)
		self.assertIsNotNone(self.last_log(
			user=MANAGER, principal="human_session", stage="preview", decision="denied",
			tool="plt_create_document", target_doctype=DOCTYPE, deny_reason="suspicious_instruction",
		))
		response = self.call_tool(client, "plt_list_documents", {"doctype": DOCTYPE, "filters": {"title": title}})
		self.assertFalse(response["isError"], response)
