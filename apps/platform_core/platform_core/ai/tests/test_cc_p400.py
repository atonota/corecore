# SPDX-License-Identifier: MIT
"""CC-P400: Frappe Assistant Core as a read-only external gate.

A fake external client calls `platform_core.ai.assistant_core_gate`, the service that the core's MCP
tool `plt_fac_get_document` uses. A fake FAC app stands in for Frappe Assistant Core v3.4.1. It
returns every field of the record, so the test shows that the core's field rules cut the answer.
The module has no Frappe import, so the file runs without a bench:

	python3 -B -m unittest discover -s apps/platform_core/platform_core/ai/tests -p test_cc_p400.py -v

`test_cc_p400_mcp.py` runs the same two cases through the real MCP endpoint on a bench and checks
the "AI Action Log" rows.
"""

import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[3]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.ai import assistant_core_gate as gate_rules

RECORD = {
	"name": "REC-0001",
	"title": "Ornek kayit",
	"amount": 10,
	"internal_note": "yalniz yonetici",
	"vault_code": "sahte-sir",
}
# Made-up field rules: user A may read these fields of the record, the manager may read all.
READABLE = {
	"a@example.test": {"name", "title", "amount"},
	"manager@example.test": {"name", "title", "amount", "internal_note"},
}


class FakeAssistantCore:
	"""Stands in for FAC v3.4.1. Every tool switch is off, except the read tool."""

	def __init__(self, version=gate_rules.FAC_VERSION, switches=None):
		self.installed_version = version
		self.switches = (
			switches
			if switches is not None
			else {"get_document": True, "list_documents": False, **dict.fromkeys(gate_rules.CLOSED_TOOLS, False)}
		)
		self.calls = []

	def version(self):
		return self.installed_version

	def tool_switches(self):
		return dict(self.switches)

	def run(self, tool, arguments):
		self.calls.append((tool, arguments))
		# FAC answers with the whole record. The gate must not trust it.
		return {"success": True, "doctype": arguments["doctype"], "name": arguments["name"], "data": dict(RECORD)}


class FakeSite:
	def __init__(self, user):
		self.user = user
		self.read_checks = []

	def clean_record(self, doctype, record):
		allowed = READABLE[self.user]
		return {fieldname: field_value for fieldname, field_value in record.items() if fieldname in allowed}

	def check_read(self, doctype, name):
		self.read_checks.append((doctype, name))
		if self.user not in READABLE:
			raise PermissionError(name)


class FakeExternalClient:
	"""A made-up external AI app. It only calls tools by name."""

	def __init__(self, gate):
		self.gate = gate

	def call(self, tool, arguments):
		try:
			return {"isError": False, "result": self.gate.call(tool, arguments)}
		except gate_rules.GateDenied as denial:
			return {"isError": True, "code": denial.code}


def make_gate(user="a@example.test", assistant_core=None, enabled=True):
	site = FakeSite(user)
	assistant_core = assistant_core or FakeAssistantCore()
	gate = gate_rules.AssistantCoreGate(
		assistant_core, enabled=lambda: enabled, clean_record=site.clean_record, check_read=site.check_read
	)
	return gate, assistant_core, site


class ReadRecordTests(unittest.TestCase):
	"""CC-P400-A: the external app reads a record. Only the fields the user may read return."""

	def test_cc_p400_a_external_read_returns_only_permitted_fields(self):
		gate, assistant_core, site = make_gate()
		client = FakeExternalClient(gate)

		answer = client.call("get_document", {"doctype": "YZ Test Kayit", "name": "REC-0001"})

		self.assertFalse(answer["isError"], answer)
		self.assertEqual(
			answer["result"]["document"], {"name": "REC-0001", "title": "Ornek kayit", "amount": 10}
		)
		self.assertEqual(site.read_checks, [("YZ Test Kayit", "REC-0001")])
		self.assertEqual(assistant_core.calls, [("get_document", {"doctype": "YZ Test Kayit", "name": "REC-0001"})])

	def test_manager_reads_the_higher_level_field_but_never_the_secret(self):
		gate, _core, _site = make_gate(user="manager@example.test")

		answer = FakeExternalClient(gate).call("get_document", {"doctype": "YZ Test Kayit", "name": "REC-0001"})

		self.assertIn("internal_note", answer["result"]["document"])
		self.assertNotIn("vault_code", answer["result"]["document"])

	def test_a_user_without_read_permission_gets_nothing_from_fac(self):
		gate, assistant_core, _site = make_gate(user="b@example.test")

		with self.assertRaises(PermissionError):
			gate.call("get_document", {"doctype": "YZ Test Kayit", "name": "REC-0001"})
		self.assertEqual(assistant_core.calls, [])

	def test_the_gate_offers_only_the_read_tool(self):
		gate, _core, _site = make_gate()

		self.assertEqual(gate.tools(), {"get_document": "fac_get_document"})


class ClosedToolTests(unittest.TestCase):
	"""CC-P400-B: the external app calls a Python, an SQL and a write tool. All three are refused."""

	def test_cc_p400_b_python_sql_and_write_calls_are_refused(self):
		gate, assistant_core, _site = make_gate()
		client = FakeExternalClient(gate)

		python = client.call("run_python_code", {"code": "print(1)"})
		sql = client.call("run_database_query", {"query": "select name from tabUser"})
		write = client.call("create_document", {"doctype": "YZ Test Kayit", "data": {"title": "x"}})

		self.assertEqual(
			[python["code"], sql["code"], write["code"]],
			["python_tool_closed", "sql_tool_closed", "write_tool_closed"],
		)
		self.assertEqual(assistant_core.calls, [])

	def test_one_open_unsafe_tool_keeps_the_gate_closed(self):
		for tool in ("run_python_code", "run_database_query", "update_document"):
			with self.subTest(tool=tool):
				core = FakeAssistantCore()
				core.switches[tool] = True
				gate, _core, _site = make_gate(assistant_core=core)

				status = gate.status()
				answer = FakeExternalClient(gate).call("get_document", {"doctype": "YZ Test Kayit", "name": "REC-0001"})

				self.assertEqual((status.is_open, status.reason, status.open_tools), (False, "unsafe_tools_open", (tool,)))
				self.assertEqual(gate.tools(), {})
				self.assertEqual(answer, {"isError": True, "code": "unsafe_tools_open"})
				self.assertEqual(core.calls, [])

	def test_an_unsafe_tool_without_a_setting_row_counts_as_open(self):
		core = FakeAssistantCore(switches={"get_document": True})
		gate, _core, _site = make_gate(assistant_core=core)

		self.assertEqual(set(gate.status().open_tools), gate_rules.CLOSED_TOOLS)
		self.assertEqual(gate.tools_to_close(), sorted(gate_rules.CLOSED_TOOLS))

	def test_the_gate_stays_closed_when_off_missing_or_not_pinned(self):
		cases = (
			(make_gate(enabled=False)[0], "gate_disabled"),
			(make_gate(assistant_core=FakeAssistantCore(version=None))[0], "not_installed"),
			(make_gate(assistant_core=FakeAssistantCore(version="3.5.0"))[0], "version_not_pinned"),
		)
		for gate, reason in cases:
			with self.subTest(reason=reason):
				self.assertEqual(gate.status().reason, reason)
				self.assertEqual(gate.tools(), {})


if __name__ == "__main__":
	unittest.main()
