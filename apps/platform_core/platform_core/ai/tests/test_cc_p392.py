# SPDX-License-Identifier: MIT
"""CC-P392: repeated steps run as one approved command, a macro of registered tools.

Expected behaviour comes from task CC-P392:

- A macro collects repeated steps into one command. Its steps are registered tools.
- A write step still opens a proposal. Nothing starts the macro on its own.
- CC-P392-A: a three-step macro runs. The steps run in order and the write step waits for approval.
- CC-P392-B: the second step fails. The third step does not run and the reply says where it stopped.

Each test builds its own in-memory `cc-p392` trial site with a fake model. The calls enter
through the product entry point `platform_core.ai.macro.run_macro`, which resolves the tools
through `platform_core.ai.registry`. The registry stands in for the real one with the same
`find` and `call_tool` contract: a read runs its handler, a write only opens a proposal.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[3]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
TRIAL_SITE = "cc-p392.example.test"


def _frappe_stand_in() -> types.ModuleType:
	stand_in = types.ModuleType("frappe")
	stand_in._ = lambda text, context=None: text
	stand_in.local = SimpleNamespace(site=TRIAL_SITE)
	return stand_in


class FakeModel:
	"""Fake summary model. It fails when told to, like an unreachable model route."""

	def __init__(self, fails: bool = False):
		self.fails = fails
		self.prompts: list[str] = []

	def complete(self, text: str) -> str:
		self.prompts.append(text)
		if self.fails:
			raise self.denied("model_unavailable", "The model route is not reachable.")
		return f"Summary: {text}"


class TrialSite:
	"""One isolated trial site: three registered tools and a registry with the product contract."""

	def __init__(self, denied, model: FakeModel):
		model.denied = denied
		self.denied = denied
		self.model = model
		self.order: list[str] = []
		self.notes: list[dict] = []
		self.proposals: list[dict] = []
		self.tools = {
			"plt_list_open_invoices": self.tool("read", self.list_invoices),
			"plt_summarize_invoices": self.tool("read", self.summarize),
			"plt_create_note": self.tool("write", self.notes.append),
		}

	@staticmethod
	def tool(kind, tool_function):
		return SimpleNamespace(kind=kind, specialist=None, handler=tool_function)

	def list_invoices(self, customer):
		return {"rows": [f"{customer}-INV-1", f"{customer}-INV-2"]}

	def summarize(self, text):
		return {"result": self.model.complete(text)}

	def find(self, name):
		return self.tools.get(name)

	def call_tool(self, name, arguments):
		tool = self.find(name)
		if tool is None:
			raise self.denied("unknown_tool", "The requested tool was not found.")
		self.order.append(name)
		if tool.kind == "write":
			self.proposals.append({"tool": name, "arguments": arguments, "status": "pending"})
			return {"status": "approval_required", "proposal_id": f"proposal-{len(self.proposals)}"}
		return tool.handler(**arguments)

	def registry_module(self) -> types.ModuleType:
		module = types.ModuleType("platform_core.ai.registry")
		module.find = self.find
		module.call_tool = self.call_tool
		return module


STEPS = [
	{"tool": "plt_list_open_invoices", "arguments": {"customer": "DEMO"}},
	{"tool": "plt_summarize_invoices", "arguments": {"text": "DEMO has two open invoices."}},
	{"tool": "plt_create_note", "arguments": {"text": "Call DEMO about open invoices."}},
]


class MacroTestCase(unittest.TestCase):
	def setUp(self):
		stand_ins = {} if REAL_FRAPPE else {"frappe": _frappe_stand_in()}
		self.enterContext(patch.dict(sys.modules, stand_ins))
		sys.modules.pop("platform_core.ai.macro", None)
		self.macro = importlib.import_module("platform_core.ai.macro")
		self.denied = importlib.import_module("platform_core.ai.errors").ToolDenied

	def run_on(self, site: TrialSite, steps=STEPS):
		with patch.dict(sys.modules, {"platform_core.ai.registry": site.registry_module()}):
			return self.macro.run_macro("weekly invoice follow-up", steps)


class ThreeStepMacroRuns(MacroTestCase):
	"""CC-P392-A: the steps run in order. The write step waits for approval."""

	def test_cc_p392_a_steps_run_in_order_and_write_waits(self):
		site = TrialSite(self.denied, FakeModel())
		self.assertEqual(site.order, [], "nothing runs before the user starts the macro")
		reply = self.run_on(site)
		self.assertEqual(site.order, [step["tool"] for step in STEPS])
		self.assertEqual(reply["status"], "approval_required")
		self.assertEqual([row["status"] for row in reply["steps"]], ["done", "done", "approval_required"])
		self.assertEqual(reply["steps"][1]["output"], {"result": "Summary: DEMO has two open invoices."})
		self.assertEqual(reply["steps"][2]["output"]["proposal_id"], "proposal-1")
		# The write step only opened a proposal. Nothing is written before a human approves it.
		self.assertEqual(site.notes, [])
		self.assertEqual([proposal["status"] for proposal in site.proposals], ["pending"])

	def test_unregistered_step_refuses_the_whole_macro_before_any_step(self):
		site = TrialSite(self.denied, FakeModel())
		steps = [*STEPS[:2], {"tool": "plt_run_shell", "arguments": {}}]
		with self.assertRaises(self.denied) as refused:
			self.run_on(site, steps)
		self.assertEqual(refused.exception.code, "unknown_tool")
		self.assertEqual(site.order, [])


class SecondStepFails(MacroTestCase):
	"""CC-P392-B: the third step does not run. The reply says where the macro stopped."""

	def test_cc_p392_b_failed_second_step_stops_the_macro(self):
		site = TrialSite(self.denied, FakeModel(fails=True))
		reply = self.run_on(site)
		self.assertEqual(site.order, ["plt_list_open_invoices", "plt_summarize_invoices"])
		self.assertEqual(reply["status"], "stopped")
		self.assertEqual(
			reply["stopped_at"],
			{"step": 2, "tool": "plt_summarize_invoices", "code": "model_unavailable"},
		)
		self.assertIn("step 2 (plt_summarize_invoices)", reply["message"])
		self.assertEqual([row["step"] for row in reply["steps"]], [1])
		self.assertEqual((site.proposals, site.notes), ([], []))


if __name__ == "__main__":
	unittest.main()
