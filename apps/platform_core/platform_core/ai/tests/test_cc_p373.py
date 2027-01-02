# SPDX-License-Identifier: MIT
"""CC-P373-A: a Flow agent gets only Corecore tools, so `execute` is an unknown tool and runs nothing.
CC-P373-B: a record event that fires a Flow Trigger opens no Flow Session.

`FlowAgentBase` repeats `FlowAgent._enabled_tool_docs` and `client_tools`, and `dispatch` repeats the
tool lookup of `frappe/flow/daemon/callback.py` `_dispatch` (Frappe 16.68.0). The agent class is mixed
from `platform_core.hooks.extend_doctype_class` as `frappe/model/document.py` does. `FlowModelBase`
repeats `FlowModel.after_insert`, which writes the assistant on the first model (`lib/agent.py`
`Agent.sync`). `stored` is the database copy Frappe loads in `check_if_latest`, never a client value.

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
	def throw(message, exc=Exception):
		raise exc(message)

	return types.SimpleNamespace(
		PermissionError=FakePermissionError,
		_=lambda text, context=None: text,
		throw=throw,
		flags=types.SimpleNamespace(in_migrate=False, in_install=False, in_patch=False, in_uninstall=False),
		get_hooks=lambda name: ["platform_core.ai.tools.read_record"] if name == "flow_tools" else [],
		get_doc=lambda doctype, name: TOOL_ROWS[name],
	)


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

	def get_doc_before_save(self):
		return self.__dict__.get("stored")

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


class FlowModelBase:
	"""Flow's controller: the first enabled model writes the assistant with Flow's own tools."""

	def __init__(self, write_assistant):
		self.write_assistant = write_assistant

	def after_insert(self):
		self.write_assistant()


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
		answer = dispatch(agent, "execute", {"code": "frappe.db.sql('drop table tabUser')"})
		self.assertEqual(answer, {"content": "Unknown tool execute.", "is_error": True})
		self.assertEqual(dispatch(agent, "run_code", {})["content"], "Unknown tool run_code.")
		self.assertEqual(CODE_RUNS, [])
		answer = dispatch(agent, "platform_core/read_record", {})
		self.assertEqual(answer, {"content": "ran", "is_error": False})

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

	def assistant(self, *tools, stored=("frappe/execute",), stored_flag=1, **values):
		"""Flow's assistant as a request or `Agent.sync` saves it over its database copy."""
		rows = [Row(tool=tool) for tool in stored]
		stored_row = Row(name="frappe/Flow", is_system_generated=stored_flag, enabled=1, tools=rows)
		values = {"is_system_generated": 1, "enabled": 1, **values}
		return self.agent_class(
			name="frappe/Flow", tools=[Row(tool=tool) for tool in tools], stored=stored_row, **values
		)

	def stored_tool(self, name, **changes):
		return self.tool_class(**{**TOOL_ROWS[name], **changes}, stored=TOOL_ROWS[name])

	def test_cc_p373_a_first_flow_model_writes_the_assistant_without_builtin_tools_at_run_time(self):
		written = []

		def write_assistant():
			self.tool_class(**TOOL_ROWS["frappe/execute"]).validate()
			agent = self.agent_class(
				name="frappe/Flow", is_system_generated=1, app="frappe", tools=[Row(tool="frappe/execute")]
			)
			agent.validate()
			written.append(agent)

		extended("Flow Model", FlowModelBase)(write_assistant).after_insert()
		self.assertEqual(dispatch(written[0], "execute", {})["content"], "Unknown tool execute.")
		self.assertEqual(CODE_RUNS, [])
		with self.assertRaises(FakePermissionError):
			write_assistant()

	def test_cc_p373_a_guard_is_back_after_a_failed_flow_model_insert(self):
		def fail():
			raise ValueError("sync failed")

		with self.assertRaises(ValueError):
			extended("Flow Model", FlowModelBase)(fail).after_insert()
		with self.assertRaises(FakePermissionError):
			self.agent("frappe/execute").validate()

	def test_cc_p373_a_app_uninstall_syncs_the_assistant(self):
		sys.modules["frappe"].flags.in_uninstall = True
		agent = self.assistant("frappe/execute", stored=())
		agent.validate()
		self.assertEqual(agent.client_tools(), [])

	def test_cc_p373_a_client_sent_system_flag_is_not_enough(self):
		new = self.agent_class(
			name="frappe/Flow", is_system_generated=1, app="frappe", tools=[Row(tool="frappe/execute")]
		)
		with self.assertRaises(FakePermissionError):
			new.validate()
		for enabled in (0, 1):
			with self.subTest(enabled=enabled), self.assertRaises(FakePermissionError):
				self.assistant("frappe/execute", stored_flag=0, enabled=enabled).validate()
		# the site's own agent with an old tool can only be switched off
		self.assistant("frappe/execute", stored_flag=0, is_system_generated=0, enabled=0).validate()

	def test_cc_p373_a_admin_switches_off_the_assistant_but_adds_no_tool(self):
		agent = self.assistant("frappe/execute", enabled=0)
		agent.validate()
		self.assertEqual(agent.client_tools(), [])
		self.assistant("frappe/execute", model="other-model").validate()
		for enabled in (0, 1):
			for added in ("frappe/execute", "run_code", "web_tool"):
				with self.subTest(added=added, enabled=enabled), self.assertRaises(FakePermissionError):
					self.assistant("platform_core/read_record", added, stored=(), enabled=enabled).validate()

	def test_cc_p373_a_admin_switches_off_a_tool_but_changes_nothing_else(self):
		for name in ("frappe/execute", "run_code", "web_tool"):
			with self.subTest(tool=name):
				self.stored_tool(name, enabled=0).validate()
				with self.assertRaises(FakePermissionError):
					self.stored_tool(name, enabled=1).validate()
		for change in ({"code": "def main():\n\treturn 1"}, {"is_system_generated": 1}, {"type": "Server"}):
			with self.subTest(change=change), self.assertRaises(FakePermissionError):
				self.stored_tool("run_code", enabled=0, **change).validate()
		with self.assertRaises(FakePermissionError):
			self.tool_class(**{**TOOL_ROWS["run_code"], "enabled": 0}).validate()

	def test_cc_p373_a_tool_needs_the_platform_core_name_and_a_listed_function(self):
		tool = TOOL_ROWS["platform_core/read_record"]
		for change in (
			{"name": "read_record"},
			{"name": "frappe/read_record"},
			{"import_path": "platform_core.ai.store.insert_log"},
		):
			with self.subTest(change=change), self.assertRaises(FakePermissionError):
				self.tool_class(**{**tool, **change}).validate()
			with self.subTest(change=change, at="run time"):
				row = Row(tool, **change)
				with patch.dict(TOOL_ROWS, {row.name: row}):
					self.assertEqual(self.agent(row.name).client_tools(), [])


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


class FakeFlowTool:
	"""`frappe.flow.lib.tool.Tool`: a tool must take `ctx`; the flow server calls it with it."""

	def __init__(self, func):
		if "ctx" not in func.__code__.co_varnames[: func.__code__.co_argcount + func.__code__.co_kwonlyargcount]:
			raise TypeError(f"Tool {func.__name__} must take `*, ctx: ToolContext`.")
		self.func, self.name = func, func.__name__

	def __call__(self, **kwargs):
		return self.func(**kwargs)


class FakeRegistry:
	"""`registry.call_tool` as `RegisteredToolRunner.run` routes it: a read runs the handler as the
	signed-in user, a write only opens a proposal. `records` is the site data, readable per user."""

	def __init__(self, frappe):
		self.frappe = frappe
		self.records = {"Customer/C-1": {"owner": "ayse@a.test", "customer_name": "Aslan Ltd"}}
		self.proposals = []
		self.handlers_run = []
		self.tools = {"read_record": "read", "update_record": "write"}

	def find(self, name):
		kind = self.tools.get(name)
		return kind and types.SimpleNamespace(name=name, kind=kind)

	def definitions(self):
		return [{"name": name, "kind": kind} for name, kind in self.tools.items()]

	def call_tool(self, name, arguments):
		from platform_core.ai.errors import ToolDenied

		user = self.frappe.session.user
		if self.tools[name] == "write":
			self.proposals.append({"tool": name, "owner": user, "arguments": arguments})
			return {"proposal_id": f"P-{len(self.proposals)}", "status": "Pending"}
		self.handlers_run.append((name, user))
		record = self.records.get(f"{arguments['doctype']}/{arguments['name']}")
		if record is None or record["owner"] != user:
			raise ToolDenied("permission", "You do not have permission for this action.")
		return {"customer_name": record["customer_name"]}


class TestCcP373Bridge(unittest.TestCase):
	"""The `flow_tools` hook gives Flow the Corecore bridge: reads with the user's rights, writes as proposals."""

	def setUp(self):
		frappe = fake_frappe()
		frappe.session = types.SimpleNamespace(user="ayse@a.test")
		tool_module = types.ModuleType("frappe.flow.lib.tool")
		tool_module.tool = FakeFlowTool
		self.registry = FakeRegistry(frappe)
		ai_package = importlib.import_module("platform_core.ai")
		for patcher in (
			patch.dict(sys.modules, {
				"frappe": frappe, "frappe.flow": types.ModuleType("frappe.flow"),
				"frappe.flow.lib": types.ModuleType("frappe.flow.lib"), "frappe.flow.lib.tool": tool_module,
				"platform_core.ai.registry": self.registry,
			}),
			patch.object(ai_package, "registry", self.registry, create=True),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		sys.modules.pop("platform_core.ai.flow_tools", None)
		hooks = importlib.import_module("platform_core.hooks")
		self.tools = {}
		for path in hooks.flow_tools:
			module, name = path.rsplit(".", 1)
			self.tools[name] = getattr(importlib.import_module(module), name)
		self.ctx = types.SimpleNamespace(user="ayse@a.test", session_id="session-1")

	def call(self, name, **arguments):
		return self.tools[name](**arguments, ctx=self.ctx)

	def test_cc_p373_bridge_write_call_opens_proposal_and_creates_no_record(self):
		before = {key: dict(record) for key, record in self.registry.records.items()}
		answer = self.call(
			"corecore_propose", tool="update_record",
			arguments={"doctype": "Customer", "name": "C-1", "changes": {"customer_name": "Kaplan"}},
		)
		self.assertEqual(answer, {"proposal_id": "P-1", "status": "Pending"})
		self.assertEqual(self.registry.records, before)
		self.assertEqual(self.registry.handlers_run, [])
		self.assertEqual([row["owner"] for row in self.registry.proposals], ["ayse@a.test"])

	def test_cc_p373_bridge_read_runs_with_the_user_rights(self):
		answer = self.call("corecore_read", tool="read_record", arguments={"doctype": "Customer", "name": "C-1"})
		self.assertEqual(answer, {"customer_name": "Aslan Ltd"})
		self.registry.records["Customer/C-2"] = {"owner": "mehmet@b.test", "customer_name": "Gizli AŞ"}
		denied = self.call("corecore_read", tool="read_record", arguments={"doctype": "Customer", "name": "C-2"})
		self.assertEqual(denied["denied"], "permission")
		self.assertNotIn("Gizli", str(denied))
		self.assertEqual(self.registry.handlers_run, [("read_record", "ayse@a.test")] * 2)

	def test_cc_p373_bridge_keeps_read_and_write_apart(self):
		denied = self.call("corecore_read", tool="update_record", arguments={"doctype": "Customer", "name": "C-1"})
		self.assertEqual(denied["denied"], "wrong_kind")
		self.assertEqual(self.call("corecore_propose", tool="read_record", arguments={})["denied"], "wrong_kind")
		self.assertEqual(self.call("corecore_read", tool="execute", arguments={})["denied"], "unknown_tool")
		self.assertEqual((self.registry.proposals, self.registry.handlers_run), ([], []))

	def test_cc_p373_bridge_refuses_a_caller_other_than_the_session_owner(self):
		for user in ("mehmet@b.test", "Guest"):
			with self.subTest(user=user):
				self.ctx.user = user
				self.registry.frappe.session.user = "Guest" if user == "Guest" else "ayse@a.test"
				answer = self.call("corecore_propose", tool="update_record", arguments={})
				self.assertEqual(answer["denied"], "session_user")
		self.assertEqual((self.registry.proposals, self.registry.handlers_run), ([], []))

	def test_cc_p373_bridge_lists_only_corecore_tools_and_passes_the_tool_guard(self):
		self.assertEqual([row["name"] for row in self.call("corecore_tools")], ["read_record", "update_record"])
		from platform_core.ai.flow_tool_guard import FlowToolPolicy

		hooks = importlib.import_module("platform_core.hooks")
		policy = FlowToolPolicy(hooks.flow_tools)
		for path in hooks.flow_tools:
			row = Row(name=f"platform_core/{path.rsplit('.', 1)[1]}", type="Imported", import_path=path, is_system_generated=1)
			self.assertTrue(policy.allows(row), path)


if __name__ == "__main__":
	unittest.main()
