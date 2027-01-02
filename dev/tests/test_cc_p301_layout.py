# SPDX-License-Identifier: MIT
"""The CC-P301 localized prompt template and usage suite stays split by responsibility (SIZE-CC-22).

`platform_core/tests/test_cc_p301.py` keeps `LocalizedPromptTemplateAndUsageTests`, the endpoint and
schema constants, and public re-exports while delegating bench-free stand-in modules and the isolated
trial site harness to dedicated modules under `platform_core/tests/`.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS_DIR = ROOT / "apps" / "platform_core" / "platform_core" / "tests"
SUITE = TESTS_DIR / "test_cc_p301.py"
BASELINE = ROOT / "dev" / "ai_readiness" / "file_length_baseline.json"
CHECKER = ROOT / "dev" / "ai_readiness" / "file_length.py"
MAX_LINES = 999

EXPECTED_TESTS = (
    "test_prompt_template_doctype_declares_locale_field_with_description",
    "test_cc_p301_a_tr_tr_user_selects_tr_template_when_only_tr_exists",
    "test_cc_p301_b_missing_user_language_falls_back_to_en_gb_template",
    "test_selection_order_prefers_exact_tag_then_language_root_then_en_gb",
    "test_cc_p301_c_same_request_in_two_languages_separates_tokens_in_usage_summary",
    "test_usage_summary_enforces_manager_role_and_locale_field_permission",
    "test_doctype_validation_and_constructor_injected_locale_service",
)

EXPECTED_EXPORTS = (
    "APP_ROOT",
    "CCP301TrialSite",
    "COMPLETE_PATH",
    "FIXED_NOW",
    "FakeLocaleModelProvider",
    "LocalizedPromptTemplateAndUsageTests",
    "NO_OAUTH_ADDRESS",
    "PACKAGE_ROOT",
    "PERMITTED_USAGE_FIELDS",
    "PLTAIPromptTemplate",
    "REAL_FRAPPE",
    "TEMPLATE_SCHEMA_PATH",
    "USAGE_LOG_SCHEMA_PATH",
    "USAGE_SUMMARY_PATH",
    "USER_MESSAGES",
    "frappe",
    "gateway",
    "gateway_api",
    "ledger",
    "model_endpoint",
    "policy",
    "prompt_templates",
    "providers",
    "usage",
)

EXPECTED_PART_SYMBOLS = {
    "cc_p301_stand_ins.py": (
        "PACKAGE_ROOT",
        "APP_ROOT",
        "REAL_FRAPPE",
        "FIXED_NOW",
        "_stand_in_module",
        "_PermissionError",
        "_DoesNotExistError",
        "_ValidationError",
        "_RedisError",
        "_LockError",
        "_CastColumn",
        "_TableRef",
        "_StandInDocument",
        "_install_stand_ins_if_needed",
    ),
    "cc_p301_trial_site.py": (
        "NO_OAUTH_ADDRESS",
        "PERMITTED_USAGE_FIELDS",
        "_trial_target",
        "FakeLocaleModelProvider",
        "_local_attribute",
        "_TrialLock",
        "_TrialCache",
        "_TrialUsageQuery",
        "CCP301TrialSite",
    ),
}


def load_file_length():
    checker_dir = str(CHECKER.parent)
    if checker_dir not in sys.path:
        sys.path.insert(0, checker_dir)
    spec = importlib.util.spec_from_file_location("size_cc_22_file_length", CHECKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def count_lines(path: Path) -> int:
    raw = path.read_bytes()
    return raw.count(b"\n") + (1 if raw and not raw.endswith(b"\n") else 0)


def parse_tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def bound_names(target: ast.AST) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        names: set[str] = set()
        for element in target.elts:
            names.update(bound_names(element))
        return names
    return set()


def top_level_definitions(tree: ast.Module) -> set[str]:
    defined: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                defined.update(bound_names(target))
        elif isinstance(node, ast.AnnAssign):
            defined.update(bound_names(node.target))
    return defined


def top_level_bindings(tree: ast.Module) -> set[str]:
    bound = top_level_definitions(tree)
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bound.add(alias.asname or alias.name.split(".")[0])
    return bound


class CCP301LayoutTests(unittest.TestCase):
    def test_suite_and_parts_stay_within_the_line_limit(self):
        self.assertLessEqual(count_lines(SUITE), MAX_LINES)
        for part_name in EXPECTED_PART_SYMBOLS:
            part_path = TESTS_DIR / part_name
            with self.subTest(part=part_name):
                self.assertTrue(part_path.is_file(), f"Missing split module {part_name}")
                self.assertLessEqual(count_lines(part_path), MAX_LINES)
        baseline_files = json.loads(BASELINE.read_text(encoding="utf-8"))["files"]
        self.assertNotIn(SUITE.relative_to(ROOT).as_posix(), baseline_files)

    def test_discovery_finds_only_suite_and_keeps_all_seven_checks(self):
        tree = parse_tree(SUITE)
        classes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
        self.assertEqual([cls.name for cls in classes], ["LocalizedPromptTemplateAndUsageTests"])
        suite_cls = classes[0]
        self.assertTrue(any("TestCase" in ast.unparse(base) for base in suite_cls.bases))
        methods = tuple(
            member.name
            for member in suite_cls.body
            if isinstance(member, ast.FunctionDef) and member.name.startswith("test_")
        )
        self.assertEqual(methods, EXPECTED_TESTS)

        for part_name in EXPECTED_PART_SYMBOLS:
            with self.subTest(part=part_name):
                self.assertFalse(part_name.startswith("test_"))
                part_tree = parse_tree(TESTS_DIR / part_name)
                for node in ast.walk(part_tree):
                    if isinstance(node, ast.ClassDef):
                        self.assertFalse(
                            any("TestCase" in ast.unparse(base) for base in node.bases),
                            f"{part_name} defines TestCase {node.name}",
                        )
                    if isinstance(node, ast.FunctionDef):
                        self.assertFalse(
                            node.name.startswith("test_"),
                            f"{part_name} defines test function {node.name}",
                        )

    def test_public_exports_and_responsibility_boundaries_stay_intact(self):
        suite_tree = parse_tree(SUITE)
        suite_bindings = top_level_bindings(suite_tree)
        for export_name in EXPECTED_EXPORTS:
            with self.subTest(export_name=export_name):
                self.assertIn(export_name, suite_bindings)

        exported_all: tuple[str, ...] = ()
        for node in suite_tree.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "__all__"
                and isinstance(node.value, (ast.List, ast.Tuple))
            ):
                exported_all = tuple(
                    elt.value
                    for elt in node.value.elts
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                )
        self.assertEqual(set(exported_all), set(EXPECTED_EXPORTS))

        suite_own_defs = top_level_definitions(suite_tree)
        for part_name, symbols in EXPECTED_PART_SYMBOLS.items():
            part_defs = top_level_definitions(parse_tree(TESTS_DIR / part_name))
            for symbol in symbols:
                with self.subTest(part=part_name, symbol=symbol):
                    self.assertIn(symbol, part_defs)
                    self.assertNotIn(symbol, suite_own_defs)

    def test_isolated_size_cc_22_sample_enforces_split_and_baseline_cleanup(self):
        checker = load_file_length()
        with tempfile.TemporaryDirectory() as sandbox_dir:
            sample_root = Path(sandbox_dir)
            checker.git_output(sample_root, "init", "--quiet")
            suite_rel = "apps/size_cc_22/tests/test_sample_locale_usage.py"
            stand_ins_rel = "apps/size_cc_22/tests/sample_locale_stand_ins.py"
            trial_site_rel = "apps/size_cc_22/tests/sample_locale_trial_site.py"
            baseline_rel = "dev/ai_readiness/file_length_baseline.json"

            full_suite_path = sample_root / suite_rel
            full_suite_path.parent.mkdir(parents=True, exist_ok=True)
            full_suite_path.write_text("line_marker = 1\n" * 1147, encoding="utf-8")
            checker.git_output(sample_root, "add", "--", suite_rel)

            untracked_findings = checker.check(sample_root)
            self.assertEqual(len(untracked_findings), 1)
            self.assertIn("1147 lines", untracked_findings[0].message)

            baseline_file = sample_root / baseline_rel
            baseline_file.parent.mkdir(parents=True, exist_ok=True)
            baseline_file.write_text(
                json.dumps({"limit": MAX_LINES, "files": {suite_rel: 1147}}),
                encoding="utf-8",
            )
            checker.git_output(sample_root, "add", "--", baseline_rel)
            self.assertEqual(checker.check(sample_root), [])

            full_suite_path.write_text("line_marker = 1\n" * 495, encoding="utf-8")
            (sample_root / stand_ins_rel).write_text("stand_in_marker = 2\n" * 290, encoding="utf-8")
            (sample_root / trial_site_rel).write_text("trial_marker = 3\n" * 440, encoding="utf-8")
            checker.git_output(sample_root, "add", "--", suite_rel, stand_ins_rel, trial_site_rel)

            stale_findings = checker.check(sample_root)
            self.assertEqual(len(stale_findings), 1)
            self.assertIn("Remove its exception", stale_findings[0].message)

            checker.update(sample_root, checker.measure(sample_root), checker.load_baseline(sample_root))
            self.assertEqual(checker.check(sample_root), [])


if __name__ == "__main__":
    unittest.main()
