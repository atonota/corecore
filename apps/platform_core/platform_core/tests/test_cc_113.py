# SPDX-License-Identifier: MIT
"""Exercise date proposals through the MCP endpoint in isolated sites."""

import json
import unittest
from unittest.mock import patch

from platform_core.tests.test_cc_107 import CC107Sandbox, FakeField, FakeMeta, frappe_mod


class TestDateProposal(unittest.TestCase):
	def setUp(self):
		meta = FakeMeta("CC113 Sample", [FakeField("due_date", "Date", label="Due date")])
		self.site = CC107Sandbox(
			site=f"cc-113-{self._testMethodName}.localhost",
			user="member@example.test",
			meta=meta,
			records=[{"name": "SAMPLE", "due_date": "2026-01-01"}],
		)
		self.enterContext(
			patch.object(frappe_mod, "get_system_settings", return_value="dd/mm/yyyy", create=True)
		)

	def suggest(self, text):
		reply = self.site.call_mcp_tool(
			"plt_update_document",
			{"doctype": self.site.meta.name, "name": "SAMPLE", "data": {"due_date": text}},
		)
		self.assertFalse(self.site.documents["SAMPLE"].saved)
		self.assertEqual(self.site.documents["SAMPLE"].get("due_date"), "2026-01-01")
		self.assertNotIn(text, json.dumps(self.site.action_logs, ensure_ascii=False))
		return reply["structuredContent"]

	def test_turkish_date_requires_approval(self):
		proposal_reply = self.suggest("14 Mart 2027")
		self.assertEqual(proposal_reply["preview"]["changes"][0]["new"], "2027-03-14")
		self.assertEqual(proposal_reply["status"], "approval_required")
		schema = self.site.call_mcp_tool("plt_get_doctype_schema", {"doctype": self.site.meta.name})
		self.assertIn("dd/mm/yyyy", schema["structuredContent"]["fields"][0]["description"])

	def test_site_order_and_leap_year(self):
		for text in ("03/04/2028", "29 ŞUBAT 2028", "2028-02-29"):
			with self.subTest(text=text):
				expected = "2028-04-03" if "/" in text else "2028-02-29"
				self.assertEqual(self.suggest(text)["preview"]["changes"][0]["new"], expected)

	def test_impossible_date_requests_correction(self):
		for text in ("31 Şubat", "31 Şubat 2027", "2027-02-29", "14 Mart"):
			with self.subTest(text=text):
				proposal_reply = self.suggest(text)
				self.assertEqual(proposal_reply["error"]["code"], "invalid_arguments")
				self.assertIn("correct", proposal_reply["error"]["message"])
				self.assertNotIn(text, proposal_reply["error"]["message"])
				self.assertFalse(self.site.proposals)
