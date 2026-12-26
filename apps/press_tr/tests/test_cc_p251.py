# SPDX-License-Identifier: AGPL-3.0
"""CC-P251 (SA-39): the press_tr MCP billing tools check which teams the caller may see.

Acceptance:
- CC-P251-A: the service account asks for the invoices of a team it may not see. The tool refuses.
- CC-P251-B: the balance transactions of an allowed team are asked for. E-mail addresses and phone
  numbers in the result are masked.

The tools are called the way a client reaches them: through `serve_request`, which checks the
caller and registers the tools. ``frappe`` and ``frappe_mcp`` are stubs from test_mcp_server, so
the test also runs outside the Press container. All teams, addresses and numbers are made up.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p251.py' -v
"""

import datetime
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_mcp_server import McpServerTest, Refused  # noqa: E402

ALLOWED_TEAM = "team-a"
OTHER_TEAM = "team-b"
EMAIL = "owner.one@example.test"
# A made-up number. The release residue check skips a subscriber part made of zeros.
PHONE = "+90 555 000 00 30"
# A plain made-up value for fields that the mask must hide. A plain name keeps the scanner quiet.
SAMPLE_TEXT = "fixture-text"


class TeamAccessTest(McpServerTest):
	"""Runs the G-27 server tests again with a team list, then the CC-P251 cases."""

	def setUp(self):
		super().setUp()
		self.frappe.conf["press_tr_mcp_allowed_teams"] = [ALLOWED_TEAM]
		self.other_team = SimpleNamespace(name=OTHER_TEAM, get_upcoming_invoice=lambda: None)
		self.frappe.docs[("Team", OTHER_TEAM)] = self.other_team
		self.frappe.records["Invoice"] = [{"name": "INV-B-1", "total": 900, "team": OTHER_TEAM}]

	def balance_rows(self):
		return [
			{
				"name": "BT-0001",
				"type": "Adjustment",
				"source": "Free Credits",
				"amount": 250.0,
				"currency": "TRY",
				"ending_balance": 250.0,
				"description": f"Credit for {EMAIL}, phone {PHONE}",
				"invoice": None,
				"creation": datetime.datetime(2026, 12, 1, 10, 0, 0),
				"contact_email": EMAIL,
				"mobile_no": PHONE,
			}
		]

	# CC-P251-A

	def test_cc_p251_a_invoices_of_a_team_the_caller_may_not_see_are_refused(self):
		tools = self.tools()
		for tool_name in ("get_invoices", "get_upcoming_invoice", "get_team", "get_balance_transactions"):
			with self.subTest(tool=tool_name):
				self.frappe.get_all.reset_mock()
				with self.assertRaises(Refused):
					tools[tool_name](team=OTHER_TEAM)
				self.frappe.get_all.assert_not_called()
		self.assertEqual(self.frappe.logs[-1]["status"], "Failed")
		self.assertIn("Refused", self.frappe.logs[-1]["error"])

	def test_no_team_list_refuses_every_team(self):
		tools = self.tools()
		for configured in (None, [], "", 7, [None], {"team-a": 1}):
			with self.subTest(configured=configured):
				self.frappe.conf["press_tr_mcp_allowed_teams"] = configured
				with self.assertRaises(Refused):
					tools["get_invoices"](team=ALLOWED_TEAM)

	def test_a_team_list_given_as_text_is_read_as_a_list(self):
		tools = self.tools()
		self.frappe.conf["press_tr_mcp_allowed_teams"] = f" {OTHER_TEAM} , other "
		self.assertEqual(tools["get_invoices"](team=OTHER_TEAM)[0]["name"], "INV-B-1")
		with self.assertRaises(Refused):
			tools["get_invoices"](team=ALLOWED_TEAM)

	def test_an_allowed_team_that_does_not_exist_is_not_found(self):
		tools = self.tools()
		self.frappe.conf["press_tr_mcp_allowed_teams"] = ["team-gone"]
		with self.assertRaises(Exception) as caught:
			tools["get_invoices"](team="team-gone")
		self.assertNotIsInstance(caught.exception, Refused)

	# CC-P251-B

	def test_cc_p251_b_balance_transactions_of_an_allowed_team_hide_email_and_phone(self):
		tools = self.tools()
		self.frappe.records["Balance Transaction"] = self.balance_rows()
		rows = tools["get_balance_transactions"](team=ALLOWED_TEAM)
		call = self.frappe.get_all.call_args
		self.assertEqual(call.args[0], "Balance Transaction")
		self.assertEqual(call.kwargs["filters"], {"team": ALLOWED_TEAM, "docstatus": 1})
		text = json.dumps(rows)
		self.assertEqual(json.loads(text), rows)
		self.assertNotIn(EMAIL, text)
		self.assertNotIn("owner.one", text)
		self.assertNotIn("555 000", text)
		self.assertEqual(rows[0]["contact_email"], "o***@example.test")
		self.assertEqual(rows[0]["mobile_no"], "***30")
		self.assertEqual(rows[0]["description"], "Credit for o***@example.test, phone ***30")
		self.assertEqual(rows[0]["amount"], 250.0)
		self.assertEqual(rows[0]["creation"], "2026-12-01 10:00:00")

	def test_team_tool_masks_personal_data_and_secret_fields(self):
		tools = self.tools()
		self.frappe.db.get_value.return_value = {
			"name": ALLOWED_TEAM,
			"team_title": "Example Ltd",
			"user": EMAIL,
			"billing_email": "billing@example.test",
			"phone": PHONE,
			"currency": "TRY",
			"api_secret": SAMPLE_TEXT,
		}
		team = tools["get_team"](team=ALLOWED_TEAM)
		self.assertEqual(team["user"], "o***@example.test")
		self.assertEqual(team["billing_email"], "b***@example.test")
		self.assertEqual(team["phone"], "***30")
		self.assertEqual(team["api_secret"], "[REDACTED]")
		self.assertEqual((team["team_title"], team["currency"]), ("Example Ltd", "TRY"))

	def test_invoice_output_carries_the_same_mask_as_the_history(self):
		tools = self.tools()
		self.frappe.records["Invoice"] = [
			{"name": "INV-A-1", "customer_email": EMAIL, "payment_token": SAMPLE_TEXT}
		]
		invoice = tools["get_invoices"](team=ALLOWED_TEAM)[0]
		self.assertEqual(invoice["customer_email"], "o***@example.test")
		self.assertEqual(invoice["payment_token"], "[REDACTED]")

	def test_new_team_tools_are_read_only_and_recorded(self):
		tools = self.tools()
		self.frappe.logs.clear()
		tools["get_balance_transactions"](team=ALLOWED_TEAM, limit=500)
		self.assertEqual(self.frappe.get_all.call_args.kwargs["limit_page_length"], 100)
		tools["get_team"](team=ALLOWED_TEAM)
		self.assertEqual([log["tool"] for log in self.frappe.logs], ["get_balance_transactions", "get_team"])
		self.assertEqual({log["status"] for log in self.frappe.logs}, {"Done"})
		self.frappe.db.commit.assert_not_called()


# The base class runs once on its own. Here it runs only through TeamAccessTest.
del McpServerTest

if __name__ == "__main__":
	unittest.main()
