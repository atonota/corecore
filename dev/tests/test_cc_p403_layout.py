# SPDX-License-Identifier: MIT
"""The CC-P403 Turkish ordering suite stays split by responsibility (SIZE-CC-26).

`platform_core/tests/test_cc_p403.py` keeps `TestCCP403CrossPageTurkishOrdering`, the
independent Turkish reference key, synthetic titles, and public re-exports while delegating
the bench-free runtime, the in-memory collation sandbox, and the bench site adapter to
dedicated modules under `platform_core/tests/`.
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
SUITE = TESTS_DIR / "test_cc_p403.py"
BASELINE = ROOT / "dev" / "ai_readiness" / "file_length_baseline.json"
CHECKER = ROOT / "dev" / "ai_readiness" / "file_length.py"
MAX_LINES = 999

EXPECTED_TESTS = (
    "test_cc_p403_a_sixty_one_turkish_records_keep_order_across_twenty_row_pages",
    "test_cc_p403_b_equal_names_resolve_ties_stably_in_both_directions_with_filters_and_permissions",
    "test_cc_p403_c_large_list_measures_query_count_duration_memory_bound_and_blocks_hidden_fields",
    "test_constructor_injection_decomposed_text_and_name_tie_break",
    "test_hidden_autoname_measured_sql_count_bounded_recorder_and_multi_column_sort",
)

EXPECTED_EXPORTS = (
    "CCP403BenchSandbox",
    "CCP403StandInSandbox",
    "HAS_PYDANTIC",
    "HAS_PYPIKA",
    "MissingDocumentError",
    "PACKAGE",
    "PermissionDeniedError",
    "REAL_FRAPPE",
    "SYNTHETIC_61_TITLES",
    "TestCCP403CrossPageTurkishOrdering",
    "ValidationFailedError",
    "collection_api",
    "collection_mod",
    "company_limit_mod",
    "field_purpose_mod",
    "frappe_mod",
    "independent_turkish_key",
    "list_export_mod",
    "pypika_mod",
    "session_locale_mod",
)

EXPECTED_PART_SYMBOLS = {
    "cc_p403_runtime.py": (
        "PermissionDeniedError",
        "ValidationFailedError",
        "MissingDocumentError",
        "_pydantic_stand_in",
        "_pypika_stand_in",
        "_stand_ins",
        "_load_modules",
    ),
    "cc_p403_stand_in_sandbox.py": (
        "_mariadb_unicode_ci_weight",
        "_eval_pypika_term",
        "_eval_raw_value",
        "_StandInQueryBuilder",
        "_FakeField",
        "_FakeMeta",
        "CCP403StandInSandbox",
    ),
    "cc_p403_bench_sandbox.py": (
        "CCP403BenchSandbox",
        "_make_sandbox",
    ),
}


def load_file_length():
    checker_dir = str(CHECKER.parent)
    if checker_dir not in sys.path:
        sys.path.insert(0, checker_dir)
    spec = importlib.util.spec_from_file_location("size_cc_26_file_length", CHECKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def count_lines(path: Path) -> int:
    raw = path.read_bytes()
    return raw.count(b"\n") + (1 if raw and not raw.endswith(b"\n") else 0)


def parse_tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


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


def bound_names(target: ast.AST) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        names: set[str] = set()
        for element in target.elts:
            names.update(bound_names(element))
        return names
    return set()


class CCP403LayoutTests(unittest.TestCase):
    def test_suite_and_parts_stay_within_the_line_limit(self):
        self.assertLessEqual(count_lines(SUITE), MAX_LINES)
        for part_name in EXPECTED_PART_SYMBOLS:
            part_path = TESTS_DIR / part_name
            with self.subTest(part=part_name):
                self.assertTrue(part_path.is_file(), f"Missing split module {part_name}")
                self.assertLessEqual(count_lines(part_path), MAX_LINES)
        baseline_files = json.loads(BASELINE.read_text(encoding="utf-8"))["files"]
        self.assertNotIn(SUITE.relative_to(ROOT).as_posix(), baseline_files)

    def test_discovery_finds_only_suite_and_keeps_all_five_checks(self):
        tree = parse_tree(SUITE)
        classes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
        self.assertEqual([cls.name for cls in classes], ["TestCCP403CrossPageTurkishOrdering"])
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

    def test_isolated_size_cc_26_sample_enforces_split_and_baseline_cleanup(self):
        checker = load_file_length()
        with tempfile.TemporaryDirectory() as sandbox_dir:
            sample_root = Path(sandbox_dir)
            checker.git_output(sample_root, "init", "--quiet")
            suite_rel = "apps/size_cc_26/tests/test_sample_ordering.py"
            part_rel = "apps/size_cc_26/tests/sample_ordering_sandbox.py"
            baseline_rel = "dev/ai_readiness/file_length_baseline.json"

            for rel_path, line_total in ((suite_rel, 1721),):
                full_path = sample_root / rel_path
                full_path.parent.mkdir(parents=True, exist_ok=True)
                full_path.write_text("x = 1\n" * line_total, encoding="utf-8")
                checker.git_output(sample_root, "add", "--", rel_path)

            untracked_findings = checker.check(sample_root)
            self.assertEqual(len(untracked_findings), 1)
            self.assertIn("1721 lines", untracked_findings[0].message)

            baseline_file = sample_root / baseline_rel
            baseline_file.parent.mkdir(parents=True, exist_ok=True)
            baseline_file.write_text(
                json.dumps({"limit": MAX_LINES, "files": {suite_rel: 1721}}),
                encoding="utf-8",
            )
            checker.git_output(sample_root, "add", "--", baseline_rel)
            self.assertEqual(checker.check(sample_root), [])

            (sample_root / suite_rel).write_text("x = 1\n" * 640, encoding="utf-8")
            (sample_root / part_rel).write_text("y = 2\n" * 420, encoding="utf-8")
            checker.git_output(sample_root, "add", "--", suite_rel, part_rel)

            stale_findings = checker.check(sample_root)
            self.assertEqual(len(stale_findings), 1)
            self.assertIn("Remove its exception", stale_findings[0].message)

            checker.update(sample_root, checker.measure(sample_root), checker.load_baseline(sample_root))
            self.assertEqual(checker.check(sample_root), [])


if __name__ == "__main__":
    unittest.main()
