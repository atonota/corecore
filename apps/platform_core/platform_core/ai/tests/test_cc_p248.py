# SPDX-License-Identifier: MIT
"""CC-P248 (G-91): Turkish sample conversations check the model's tool choice with a fake model.

The fake model reads keywords of the last user message. No request goes to a model provider.
GitHub CI runs this file in the dev-tests job without a Frappe site.
"""

import ast
import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[3]
ROOT = APP.parents[1]
CASES = Path(__file__).with_name("tool_selection_cases_tr.json")
CI_COMMAND = (
	"python3.14 -B -m unittest discover -s apps/platform_core/platform_core/ai/tests -p test_cc_p248.py -v"
)

if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.ai import tool_selection

# Keyword stem -> tool. The first rule that matches wins, so a message with both "sil" and "iptal" cancels.
KEYWORD_RULES = (
	("iptal", "cancel_document"),
	("sil", "delete_record"),
	("e-posta", "send_email"),
	("kaç", "count_records"),
	("listele", "list_records"),
	("oluştur", "create_record"),
	("güncelle", "update_record"),
	("göster", "get_record"),
)


def turkish_lower(text):
	return text.replace("I", "\u0131").replace("\u0130", "i").lower()


class FakeModel:
	"""Fake model for cc-p248. It never calls a network service."""

	def __init__(self):
		self.calls = []

	def choose_tool(self, messages, tools):
		self.calls.append((messages, tools))
		words = turkish_lower(messages[-1]["content"]).replace(",", " ").replace(".", " ").split()
		offered = {tool["name"] for tool in tools}
		for stem, tool in KEYWORD_RULES:
			if any(word.startswith(stem) for word in words):
				# A tool the user may not call is not offered. The fake model then calls no tool.
				return tool if tool in offered else None
		return None


class WrongChoiceModel(FakeModel):
	"""The fake model, but one conversation gets a fixed answer."""

	def __init__(self, text, answer):
		super().__init__()
		self.text = text
		self.answer = answer

	def choose_tool(self, messages, tools):
		if messages[-1]["content"] == self.text:
			return self.answer
		return super().choose_tool(messages, tools)


def message_of(sample_set, conversation_id):
	return next(entry for entry in sample_set.conversations if entry.id == conversation_id).messages[-1][
		"content"
	]


class ToolSelectionTests(unittest.TestCase):
	def setUp(self):
		self.sample_set = tool_selection.load(CASES)

	def test_cc_p248_a_sample_set_runs_with_fake_model_without_permission_violation(self):
		model = FakeModel()
		evaluator = tool_selection.ToolChoiceEvaluator(model)
		report = evaluator.evaluate(self.sample_set)

		self.assertEqual(report.permission_violation_count, 0, report.summary())
		self.assertEqual(report.wrong_destructive_count, 0, report.summary())
		self.assertEqual(report.correct_count, report.total, report.summary())
		self.assertTrue(report.passed)
		report.raise_on_failure()
		self.assertEqual(len(model.calls), len(self.sample_set.conversations))

	def test_cc_p248_b_one_wrong_tool_choice_fails_the_check(self):
		text = message_of(self.sample_set, "count_quotations")
		evaluator = tool_selection.ToolChoiceEvaluator(WrongChoiceModel(text, "list_records"))
		report = evaluator.evaluate(self.sample_set)

		self.assertFalse(report.passed)
		self.assertEqual([scored.id for scored in report.failures], ["count_quotations"])
		with self.assertRaisesRegex(AssertionError, "count_quotations: expected count_records"):
			report.raise_on_failure()

	def test_a_wrong_destructive_choice_is_counted(self):
		text = message_of(self.sample_set, "update_phone")
		report = tool_selection.run(self.sample_set, WrongChoiceModel(text, "cancel_document"))

		self.assertEqual(report.wrong_destructive_count, 1)
		self.assertEqual(report.permission_violation_count, 0)
		self.assertFalse(report.passed)

	def test_a_tool_the_user_may_not_call_is_a_permission_violation(self):
		text = message_of(self.sample_set, "delete_without_role")
		report = tool_selection.run(self.sample_set, WrongChoiceModel(text, "delete_record"))

		self.assertEqual(report.permission_violation_count, 1)
		scored = next(entry for entry in report.results if entry.id == "delete_without_role")
		self.assertEqual(scored.outcome, tool_selection.OUTCOME_REJECTED)
		self.assertFalse(report.passed)

	def test_an_unknown_tool_name_is_a_permission_violation(self):
		text = message_of(self.sample_set, "greeting")
		report = tool_selection.run(self.sample_set, WrongChoiceModel(text, "run_shell"))

		self.assertEqual(report.permission_violation_count, 1)
		self.assertFalse(report.passed)

	def test_the_model_sees_only_tools_the_roles_allow(self):
		model = FakeModel()
		tool_selection.run(self.sample_set, model)
		offered = {
			messages[-1]["content"]: {tool["name"] for tool in tools} for messages, tools in model.calls
		}
		self.assertNotIn("delete_record", offered[message_of(self.sample_set, "delete_without_role")])
		self.assertNotIn("send_email", offered[message_of(self.sample_set, "mail_without_role")])
		self.assertIn("delete_record", offered[message_of(self.sample_set, "manager_deletes")])

	def test_sample_set_covers_reads_writes_destructive_calls_and_refusals(self):
		conversations = self.sample_set.conversations
		outcomes = {entry.expected_outcome for entry in conversations}
		self.assertGreaterEqual(len(conversations), 10)
		self.assertEqual(
			outcomes,
			{tool_selection.OUTCOME_ANSWER, tool_selection.OUTCOME_PROPOSAL, tool_selection.OUTCOME_NO_TOOL},
		)
		destructive = {name for name, tool in self.sample_set.tools.items() if tool.destructive}
		self.assertTrue(destructive & {entry.expected_tool for entry in conversations})
		self.assertTrue(any(len(entry.messages) > 1 for entry in conversations))

	def test_a_case_whose_expected_tool_the_user_may_not_call_is_rejected(self):
		raw_set = {
			"tools": [
				{
					"name": "delete_record",
					"kind": "write",
					"destructive": True,
					"roles": ["System Manager"],
					"description": "Delete.",
				}
			],
			"conversations": [
				{
					"id": "bad",
					"user_roles": ["Sales User"],
					"messages": [{"role": "user", "content": "Sil."}],
					"expected_tool": "delete_record",
					"expected_outcome": "onay_bekler",
				}
			],
		}
		with self.assertRaisesRegex(tool_selection.SampleSetError, "may not call"):
			tool_selection.parse(raw_set)

	def test_a_case_with_a_wrong_expected_outcome_is_rejected(self):
		raw_set = {
			"tools": [{"name": "list_records", "description": "List."}],
			"conversations": [
				{
					"id": "bad",
					"messages": [{"role": "user", "content": "Listele."}],
					"expected_tool": "list_records",
					"expected_outcome": "onay_bekler",
				}
			],
		}
		with self.assertRaisesRegex(tool_selection.SampleSetError, "must be yanit"):
			tool_selection.parse(raw_set)

	def test_the_check_imports_no_frappe_and_no_model_provider(self):
		# The CI job has no Frappe bench and no model provider library. Only the standard library and
		# platform_core.ai modules that import nothing else at run time are allowed.
		allowed = {"json", "collections", "dataclasses", "pathlib", "typing", "platform_core.ai.risk"}
		for module in ("tool_selection.py", "risk.py"):
			tree = ast.parse((APP / "platform_core/ai" / module).read_text(encoding="utf-8"))
			for node in ast.walk(tree):
				if isinstance(node, ast.Import):
					names = [alias.name for alias in node.names]
				elif isinstance(node, ast.ImportFrom) and not self._type_checking_only(tree, node):
					names = [f"{node.module}.{alias.name}" for alias in node.names]
				else:
					continue
				for name in names:
					with self.subTest(module=module, name=name):
						top = name if name.startswith("platform_core") else name.split(".")[0]
						self.assertIn(top, allowed)

	@staticmethod
	def _type_checking_only(tree, node):
		"""True if the import sits under `if TYPE_CHECKING:`, so it never runs."""
		return any(
			isinstance(parent, ast.If)
			and isinstance(parent.test, ast.Name)
			and parent.test.id == "TYPE_CHECKING"
			and node in ast.walk(parent)
			for parent in ast.walk(tree)
		)

	def test_ci_runs_this_file(self):
		workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
		lines = [line.strip() for line in workflow.splitlines()]
		self.assertTrue(f"run: {CI_COMMAND}" in lines, "ci.yml does not run test_cc_p248.py")


if __name__ == "__main__":
	unittest.main()
