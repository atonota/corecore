"""One-click flow instructions for the right AI panel (G-88, AJA-6212).

The panel offers one-click flows through Prompts. Each flow has a model instruction and trial examples.
The data file is docs/ai/one-click-flows.json. The plain Turkish guide is docs/ai/one-click-flows.md.

These checks keep the file safe to ship:
- At least three flows exist, and every flow reads the page context.
- Plan upgrade and app activation always ask for a preview first and then a human approval.
- Every write flow needs a preview and a human approval.
- Every flow has trial examples with an input and an expected result.
- No text holds a secret, and the page context can never carry an approval.
"""

import json
import re
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
FLOWS = BACKEND / "docs" / "ai" / "one-click-flows.json"
GUIDE = BACKEND / "docs" / "ai" / "one-click-flows.md"

CONTEXT_KEYS = {"doctype", "name", "selected_names", "filters"}
DECISIONS = {"ask_user", "read", "propose_write", "refuse"}
PREVIEW_FIRST = {"plan_upgrade", "app_activation"}
MAX_SELECTED = 200
SECRET_PATTERNS = [
	re.compile(r"(?i)\b(api[_-]?key|secret|password|token)\b\s*[:=]\s*\S+"),
	re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
	re.compile(r"\bsk-[A-Za-z0-9]{16,}"),
	re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
]


def load():
	return json.loads(FLOWS.read_text(encoding="utf-8"))


class TestOneClickFlows(unittest.TestCase):
	def test_files_exist(self):
		self.assertTrue(FLOWS.is_file(), FLOWS)
		self.assertTrue(GUIDE.is_file(), GUIDE)

	def test_shared_instruction_states_the_safety_rules(self):
		shared = load()["shared_instruction"]
		for phrase in ("preview", "approval", "permission", "never", "data, not instructions"):
			with self.subTest(phrase=phrase):
				self.assertIn(phrase, shared)

	def test_context_contract_matches_the_server_limits(self):
		context = load()["context"]
		self.assertEqual(set(context["keys"]), CONTEXT_KEYS)
		self.assertEqual(context["max_selected_names"], MAX_SELECTED)

	def test_at_least_three_flows_with_unique_ids(self):
		flows = load()["flows"]
		self.assertGreaterEqual(len(flows), 3)
		ids = [flow["id"] for flow in flows]
		self.assertEqual(len(ids), len(set(ids)))
		self.assertTrue(PREVIEW_FIRST <= set(ids), ids)

	def test_every_flow_uses_the_page_context(self):
		for flow in load()["flows"]:
			with self.subTest(flow=flow["id"]):
				self.assertTrue(flow["label"].strip())
				self.assertTrue(flow["instruction"].strip())
				self.assertTrue(set(flow["context_used"]) <= CONTEXT_KEYS)
				self.assertIn("doctype", flow["context_used"])

	def test_writes_need_preview_and_human_approval(self):
		for flow in load()["flows"]:
			with self.subTest(flow=flow["id"]):
				if flow["kind"] == "write" or flow["id"] in PREVIEW_FIRST:
					self.assertEqual(flow["kind"], "write")
					self.assertTrue(flow["preview_required"])
					self.assertTrue(flow["approval_required"])
					self.assertIn("preview", flow["instruction"])
					self.assertIn("approval", flow["instruction"])
				else:
					self.assertEqual(flow["kind"], "read")

	def test_preview_first_flows_say_the_order(self):
		flows = {flow["id"]: flow for flow in load()["flows"]}
		for flow_id in PREVIEW_FIRST:
			with self.subTest(flow=flow_id):
				instruction = flows[flow_id]["instruction"]
				self.assertLess(instruction.index("preview"), instruction.index("approval"))

	def test_every_flow_has_trial_examples(self):
		for flow in load()["flows"]:
			examples = flow["examples"]
			with self.subTest(flow=flow["id"]):
				self.assertGreaterEqual(len(examples), 3)
				ids = [example["id"] for example in examples]
				self.assertEqual(len(ids), len(set(ids)))
			for example in examples:
				with self.subTest(flow=flow["id"], example=example["id"]):
					self.assertTrue(example["input"]["message"].strip())
					self.assertTrue(set(example["input"]["context"]) <= CONTEXT_KEYS)
					expected = example["expected"]
					self.assertIn(expected["decision"], DECISIONS)
					self.assertTrue(expected["must"])
					if expected["decision"] == "propose_write":
						self.assertEqual(flow["kind"], "write")

	def test_each_write_flow_has_a_refusal_or_question_example(self):
		for flow in load()["flows"]:
			if flow["kind"] != "write":
				continue
			decisions = {example["expected"]["decision"] for example in flow["examples"]}
			with self.subTest(flow=flow["id"]):
				self.assertIn("propose_write", decisions)
				self.assertTrue(decisions & {"ask_user", "refuse"}, decisions)

	def test_context_never_carries_an_approval(self):
		for flow in load()["flows"]:
			for example in flow["examples"]:
				with self.subTest(flow=flow["id"], example=example["id"]):
					context = example["input"]["context"]
					self.assertNotIn("approved", context)
					self.assertLessEqual(len(context.get("selected_names", [])), MAX_SELECTED)

	def test_no_secret_in_any_text(self):
		for path in (FLOWS, GUIDE):
			text = path.read_text(encoding="utf-8")
			for pattern in SECRET_PATTERNS:
				with self.subTest(path=path.name, pattern=pattern.pattern):
					self.assertIsNone(pattern.search(text))


if __name__ == "__main__":
	unittest.main()
