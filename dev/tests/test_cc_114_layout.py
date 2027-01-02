# SPDX-License-Identifier: MIT
"""SIZE-CC-14: `platform_core/tests/test_cc_114.py` stays split by responsibility.

`test_cc_114.py` holds the CC-114 acceptance and service rule `TestCase` classes and re-exports the
original public symbols. `cc_114_stand_ins.py` holds the bench-free framework boundary stand-ins and
product module loader. `cc_114_sandbox.py` holds the isolated per-site arena and domain doubles.
"""

import ast
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS_DIR = ROOT / "apps" / "platform_core" / "platform_core" / "tests"
SUITE_REL = "apps/platform_core/platform_core/tests/test_cc_114.py"
PARTS_REL = (
	SUITE_REL,
	"apps/platform_core/platform_core/tests/cc_114_stand_ins.py",
	"apps/platform_core/platform_core/tests/cc_114_sandbox.py",
)
BASELINE_PATH = ROOT / "dev" / "ai_readiness" / "file_length_baseline.json"
CHECKER_PATH = ROOT / "dev" / "ai_readiness" / "file_length.py"
AI_REGISTRY_TEST = ROOT / "apps" / "platform_core" / "platform_core" / "ai" / "tests" / "test_registry.py"
MAX_LINES = 999

EXPECTED_TESTS = {
	"TestCC114PermittedOpenCode": [
		"test_cc_114_a_permitted_open_code_is_shown_with_its_own_label",
	],
	"TestCC114InventedOptionCode": [
		"test_cc_114_b_invented_option_code_is_rejected_without_adding_options",
	],
	"TestCC114ServiceRules": [
		"test_constructor_validates_injected_collaborators",
		"test_reads_updated_option_codes_at_runtime_without_stale_cache",
		"test_permission_denial_sends_nothing_to_model_and_no_model_returns_manual_schema",
		"test_gateway_option_suggester_parses_structured_reply_and_enforces_enum",
	],
}

EXPECTED_PUBLIC_NAMES = {
	"CC114Sandbox",
	"FIXED_INSTANT",
	"FakeDocument",
	"FakeField",
	"FakeMeta",
	"FixedOptionSuggester",
	"LABEL_CLOSED",
	"LABEL_DRAFT",
	"LABEL_OPEN",
	"LABEL_PUBLISHED",
	"PACKAGE",
	"REAL_FRAPPE",
	"TestCC114InventedOptionCode",
	"TestCC114PermittedOpenCode",
	"TestCC114ServiceRules",
	"ai_api",
	"ai_proposals",
	"ai_store",
	"field_rules",
	"frappe_mod",
	"genui_mod",
	"sdk_mod",
}


def _load_file_length():
	checker_dir = str(CHECKER_PATH.parent)
	if checker_dir not in sys.path:
		sys.path.insert(0, checker_dir)
	spec = importlib.util.spec_from_file_location("size_cc_14_file_length", CHECKER_PATH)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def _top_level_public_names(tree: ast.Module) -> set[str]:
	exposed: set[str] = set()
	for node in tree.body:
		if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
			if not node.name.startswith("_"):
				exposed.add(node.name)
		elif isinstance(node, ast.ImportFrom):
			for alias in node.names:
				bound = alias.asname or alias.name
				if bound != "*" and not bound.startswith("_"):
					exposed.add(bound)
		elif isinstance(node, ast.Assign):
			for target in node.targets:
				for child in ast.walk(target):
					if isinstance(child, ast.Name) and not child.id.startswith("_"):
						exposed.add(child.id)
	return exposed


class TestCC114Layout(unittest.TestCase):
	def test_size_cc_14_isolated_sample_enforces_limit_and_split(self):
		checker = _load_file_length()
		with tempfile.TemporaryDirectory() as workspace_dir:
			sample_root = Path(workspace_dir)
			checker.git_output(sample_root, "init", "--quiet")

			def write_tracked(rel_path: str, text: str) -> None:
				full_path = sample_root / rel_path
				full_path.parent.mkdir(parents=True, exist_ok=True)
				full_path.write_text(text, encoding="utf-8")
				checker.git_output(sample_root, "add", "--", rel_path)

			sample_suite = "apps/size_cc_14/tests/test_sample_select.py"
			sample_arena = "apps/size_cc_14/tests/sample_select_sandbox.py"
			over_limit = "".join(f"line_{index} = {index}\n" for index in range(1114))
			write_tracked(sample_suite, over_limit)
			findings_before = checker.check(sample_root)
			self.assertEqual(len(findings_before), 1)
			self.assertIn("1114 lines", findings_before[0].text())

			write_tracked(
				"dev/ai_readiness/file_length_baseline.json",
				json.dumps({"limit": MAX_LINES, "files": {sample_suite: 1114}}),
			)
			write_tracked(sample_arena, "".join(f"arena_{index} = {index}\n" for index in range(600)))
			write_tracked(sample_suite, "".join(f"case_{index} = {index}\n" for index in range(520)))
			stale_findings = checker.check(sample_root)
			self.assertEqual(len(stale_findings), 1)
			self.assertIn("Remove its exception", stale_findings[0].text())

			write_tracked(
				"dev/ai_readiness/file_length_baseline.json",
				json.dumps({"limit": MAX_LINES, "files": {}}),
			)
			self.assertEqual(checker.check(sample_root), [])

	def test_cc_114_source_and_parts_stay_within_line_limit_without_baseline_debt(self):
		checker = _load_file_length()
		for rel_path in PARTS_REL:
			with self.subTest(path=rel_path):
				full_path = ROOT / rel_path
				self.assertTrue(full_path.is_file(), f"Missing split module: {rel_path}")
				line_count = checker.count_lines(full_path.read_bytes())
				self.assertLessEqual(line_count, MAX_LINES)

		baseline_files = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))["files"]
		self.assertNotIn(SUITE_REL, baseline_files)

	def test_cc_114_discovery_public_names_and_ai_boundary_registration_stay_intact(self):
		discovered_files = sorted(path.name for path in TESTS_DIR.glob("test_*cc_114*.py"))
		self.assertEqual(discovered_files, ["test_cc_114.py"])

		suite_tree = ast.parse((ROOT / SUITE_REL).read_text(encoding="utf-8"))
		test_classes = {
			node.name: [
				member.name
				for member in node.body
				if isinstance(member, ast.FunctionDef) and member.name.startswith("test_")
			]
			for node in suite_tree.body
			if isinstance(node, ast.ClassDef) and node.name.startswith("Test")
		}
		self.assertEqual(test_classes, EXPECTED_TESTS)
		self.assertGreaterEqual(_top_level_public_names(suite_tree), EXPECTED_PUBLIC_NAMES)

		registry_tree = ast.parse(AI_REGISTRY_TEST.read_text(encoding="utf-8"))
		outside_entries = next(
			set(ast.literal_eval(node.value))
			for node in registry_tree.body
			if isinstance(node, ast.Assign)
			and len(node.targets) == 1
			and isinstance(node.targets[0], ast.Name)
			and node.targets[0].id == "OUTSIDE_TESTS"
		)
		for rel_path in PARTS_REL:
			self.assertIn(Path(rel_path).name, outside_entries)


if __name__ == "__main__":
	unittest.main()
