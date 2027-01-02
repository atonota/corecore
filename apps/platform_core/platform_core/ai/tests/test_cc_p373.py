# SPDX-License-Identifier: MIT
"""CC-P373-A: a Flow agent gets only Corecore tools, so `execute` is an unknown tool and runs nothing.
CC-P373-B: a record event that fires a Flow Trigger opens no Flow Session.

`FlowAgentBase` repeats `FlowAgent._enabled_tool_docs` and `client_tools`, and `dispatch` repeats the
tool lookup of `frappe/flow/daemon/callback.py` `_dispatch` (Frappe 16.68.0). The agent class is mixed
from `platform_core.hooks.extend_doctype_class` as `frappe/model/document.py` does.

`FakeFlow` repeats the steps of Flow's `new_session` and `triggers.fire` (Frappe 16.68.0,
`frappe/flow/lib/session.py` and `frappe/flow/triggers/triggers.py`): the row is inserted, then the
flow server gets the session. The insert runs the "Flow Session" `before_insert` hooks by their dotted
name from `platform_core.hooks`, as Frappe does. A fake `frappe` module stands in for the bench, so the
file runs without one:

	python3 -B -m unittest discover -s apps/platform_core/platform_core/ai/tests -p test_cc_p373.py -v
"""

import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[3]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))


class FakePermissionError(Exception):
	pass


def fake_frappe():
	module = types.ModuleType("frappe")
	module.PermissionError = FakePermissionError
	module._ = lambda text, context=None: text

	def throw(message, exc=Exception):
		raise exc(message)

	module.throw = throw
	module.flags = types.SimpleNamespace(in_migrate=False, in_install=False, in_patch=False)
	module.db = types.SimpleNamespace(get_value=lambda doctype, name, fields, as_dict=False: TOOL_ROWS.get(name))
	return module


class Row(dict):
	__getattr__ = dict.get


CODE_RUNS = []
TOOL_ROWS = {
	# Flow's own code tool, as `sync_builtin_tools` writes it
	"frappe/execute": Row(
		name="frappe/execute", type="Imported", import_path="frappe.flow.tools.builtins.execute",
		is_system_generated=1, enabled=1,
	),
	"run_code": Row(name="run_code", type="Script", code="def main():\n\tpass", enabled=1),
	"web_tool": Row(name="web_tool", type="Server", is_system_generated=1, enabled=1),
	"platform_core/read_record": Row(
		name="platform_core/read_record", type="Imported",
		import_path="platform_core.ai.tools.read_record", is_system_generated=1, enabled=1,
	),
}


class FakeTool:
	def __init__(self, name):
		self.name = name

	def __call__(self, **kwargs):
		CODE_RUNS.append(self.name)
		return "ran"


class FlowAgentBase:
	"""Flow's controller: every tool list of the agent comes from `_enabled_tool_docs`."""

	def __init__(self, **values):
		self.__dict__.update(values)

	def get(self, key, default=None):
		return self.__dict__.get(key, default)

	def validate(self):
		pass

	def _enabled_tool_docs(self):
		for row in self.tools:
			if TOOL_ROWS[row.tool].enabled:
				yield TOOL_ROWS[row.tool]

	def client_tools(self, session=None):
		return [FakeTool(doc.name.removeprefix("frappe/")) for doc in self._enabled_tool_docs()]


class FlowToolBase(FlowAgentBase):
	pass


def extended(doctype, base):
	hooks = importlib.import_module("platform_core.hooks")
	mixins = []
	for path in reversed(hooks.extend_doctype_class[doctype]):
		module, name = path.rsplit(".", 1)
		mixins.append(getattr(importlib.import_module(module), name))
	return type(doctype.replace(" ", ""), (*mixins, base), {})


def dispatch(agent, name, args):
	"""`callback._dispatch`: the tool is looked up in the agent's client tools by name."""
	tool = next((tool for tool in agent.client_tools("session-1") if tool.name == name), None)
	if tool is None:
		return {"content": f"Unknown tool {name}.", "is_error": True}
	return {"content": tool(**args), "is_error": False}


class FakeFlow:
	"""Flow's session start: insert the row with the doc_events hooks, then call the flow server."""

	def __init__(self):
		self.sessions = []
		self.server_sessions = []

	def _run_hooks(self, doc, method):
		hooks = importlib.import_module("platform_core.hooks")
		for path in hooks.doc_events.get("Flow Session", {}).get(method, []):
			module, name = path.rsplit(".", 1)
			getattr(importlib.import_module(module), name)(doc, method)

	def new_session(self, source="Manual", approval_mode=None):
		doc = {
			"doctype": "Flow Session",
			"source": source,
			"approval_mode": "Auto-approve" if source == "Trigger" else approval_mode or "Auto",
		}
		self._run_hooks(doc, "before_insert")
		self.sessions.append(doc)
		self.server_sessions.append(doc)
		return doc

	def fire_record_event(self):
		"""`triggers.fire` runs the agent with source "Trigger" for a saved record."""
		return self.new_session(source="Trigger")


class TestCcP373A(unittest.TestCase):
	def setUp(self):
		patcher = patch.dict(sys.modules, {"frappe": fake_frappe()})
		patcher.start()
		self.addCleanup(patcher.stop)
		CODE_RUNS.clear()
		self.agent_class = extended("Flow Agent", FlowAgentBase)
		self.tool_class = extended("Flow Tool", FlowToolBase)

	def agent(self, *tools):
		return self.agent_class(name="Helper", tools=[Row(tool=tool) for tool in tools])

	def test_cc_p373_a_agent_calls_execute_gets_unknown_tool_and_no_code_runs(self):
		agent = self.agent("frappe/execute", "run_code", "platform_core/read_record")
		answer = dispatch(agent, "execute", {"code": "frappe.db.sql('drop table tabUser')", "description": "x"})
		self.assertEqual(answer, {"content": "Unknown tool execute.", "is_error": True})
		self.assertEqual(dispatch(agent, "run_code", {})["content"], "Unknown tool run_code.")
		self.assertEqual(CODE_RUNS, [])
		self.assertEqual(dispatch(agent, "platform_core/read_record", {}), {"content": "ran", "is_error": False})

	def test_cc_p373_a_agent_validation_refuses_builtin_script_and_server_tools(self):
		for tool in ("frappe/execute", "run_code", "web_tool"):
			with self.subTest(tool=tool), self.assertRaises(FakePermissionError):
				self.agent("platform_core/read_record", tool).validate()
		self.agent("platform_core/read_record").validate()

	def test_cc_p373_a_tool_validation_accepts_only_platform_core_tools(self):
		for name in ("frappe/execute", "run_code", "web_tool"):
			with self.subTest(tool=name), self.assertRaises(FakePermissionError):
				self.tool_class(**TOOL_ROWS[name]).validate()
		outside = Row(TOOL_ROWS["platform_core/read_record"], import_path="platform_corex.tools.read_record")
		with self.assertRaises(FakePermissionError):
			self.tool_class(**outside).validate()
		self.tool_class(**TOOL_ROWS["platform_core/read_record"]).validate()

	def test_cc_p373_a_flow_sync_at_migrate_still_writes_its_rows(self):
		"""Flow writes its own tools and assistant in after_migrate; the runtime filter still hides them."""
		sys.modules["frappe"].flags.in_migrate = True
		self.tool_class(**TOOL_ROWS["frappe/execute"]).validate()
		agent = self.agent("frappe/execute")
		agent.validate()
		self.assertEqual(agent.client_tools(), [])


class TestCcP373B(unittest.TestCase):
	def setUp(self):
		patcher = patch.dict(sys.modules, {"frappe": fake_frappe()})
		patcher.start()
		self.addCleanup(patcher.stop)
		self.flow = FakeFlow()

	def test_cc_p373_b_record_event_trigger_opens_no_session(self):
		with self.assertRaises(FakePermissionError):
			self.flow.fire_record_event()
		self.assertEqual(self.flow.sessions, [])
		self.assertEqual(self.flow.server_sessions, [])

	def test_cc_p373_b_manual_auto_approve_session_is_refused(self):
		with self.assertRaises(FakePermissionError):
			self.flow.new_session(approval_mode="Auto-approve")
		self.assertEqual(self.flow.server_sessions, [])

	def test_cc_p373_b_manual_session_that_asks_still_opens(self):
		for mode in ("Ask", "Auto"):
			self.flow.new_session(approval_mode=mode)
		self.assertEqual([doc["approval_mode"] for doc in self.flow.server_sessions], ["Ask", "Auto"])

	def test_cc_p373_b_hook_is_registered_once(self):
		hooks = importlib.import_module("platform_core.hooks")
		self.assertEqual(
			hooks.doc_events["Flow Session"]["before_insert"],
			["platform_core.ai.flow_session_guard.refuse_unattended_session"],
		)


if __name__ == "__main__":
	unittest.main()
