# SPDX-License-Identifier: MIT
"""Exercise the G-118 dependency check against isolated repository files."""

import importlib.util
import contextlib
import io
import json
import runpy
import shutil
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch

CHECK = Path(__file__).resolve().parents[1] / "licenses/check_dependencies.py"
spec = importlib.util.spec_from_file_location("check_dependencies", CHECK)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


class DependencyLicenses(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.part = "apps/platform_core"
        (self.root / self.part).mkdir(parents=True)
        self.records = self.root / "dev/licenses"
        self.records.mkdir(parents=True)
        self.registry()
        self.decisions([])

    def manifest(self, name, content):
        (self.root / self.part / name).write_text(content, encoding="utf-8")

    def registry(self, **licenses):
        rows = [dict(package=name, license=spdx, source="fixture") for name, spdx in licenses.items()]
        (self.records / "dependency-licenses.json").write_text(json.dumps(rows))

    def decisions(self, rows):
        (self.records / "dependency-decisions.json").write_text(json.dumps(rows))

    def check(self):
        return checker.check(self.root)

    def test_python_names_only_and_frappe_table(self):
        self.manifest("pyproject.toml", """
[project]
dependencies = ["Some_Lib[extra] >= 9; python_version > '3'", "fork @ file:///fixture"]
[tool.bench.frappe-dependencies]
framework = "anything"
[project.optional-dependencies]
test = ["ignored"]
""")
        self.registry(**dict.fromkeys(["some-lib", "fork", "framework"], "MIT"))
        self.assertEqual(self.check(), ([], 0))

    def test_missing_and_unused_registry_rows(self):
        self.manifest("pyproject.toml", '[project]\ndependencies=["missing"]')
        self.registry(unused="MIT")
        problems, pending = self.check()
        self.assertEqual(len(problems), 2)
        self.assertIn("missing", " ".join(problems))
        self.assertIn("unused", " ".join(problems))
        self.assertEqual(pending, 0)

    def test_pending_decision_matches_part_package_and_license(self):
        self.manifest("pyproject.toml", '[project]\ndependencies=["lib"]')
        for spdx in ("GPL-3.0-only", "AGPL-3.0-only", "unverified"):
            with self.subTest(spdx=spdx):
                self.registry(lib=spdx)
                row = dict(part=self.part, package="lib", license=spdx, status="karar bekliyor")
                self.decisions([dict(row, part="another")])
                self.assertTrue(self.check()[0])
                self.decisions([row])
                self.assertEqual(self.check(), ([], 1))

    def test_broken_manifest_is_one_problem(self):
        self.manifest("pyproject.toml", "{")
        problems, _ = self.check()
        self.assertEqual(len(problems), 1)
        self.assertIn("pyproject.toml", problems[0])

    def test_manifest_link_outside_repository_is_one_problem(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "pyproject.toml"
        target.write_text('[project]\ndependencies=["lib"]', encoding="utf-8")
        (self.root / self.part / "pyproject.toml").symlink_to(target)
        self.registry(lib="MIT")
        self.assertEqual(self.check()[0], [f"{self.part}/pyproject.toml: unreadable or invalid"])

    def test_manifest_link_without_target_is_one_problem(self):
        (self.root / self.part / "pyproject.toml").symlink_to(self.root / "missing.toml")
        self.assertEqual(self.check()[0], [f"{self.part}/pyproject.toml: unreadable or invalid"])

    def test_manifest_link_inside_repository_is_read(self):
        self.manifest("shared.toml", '[project]\ndependencies=["lib"]')
        (self.root / self.part / "pyproject.toml").symlink_to(self.root / self.part / "shared.toml")
        self.registry(lib="MIT")
        self.assertEqual(self.check(), ([], 0))

    def test_parts_file_link_outside_repository_is_an_error(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "test_license_files.py"
        target.write_text('PARTS = {"outside": None}', encoding="utf-8")
        (self.root / "dev/tests").mkdir(parents=True)
        (self.root / "dev/tests/test_license_files.py").symlink_to(target)
        with self.assertRaisesRegex(ValueError, "outside repository"):
            checker.load_parts(self.root)

    def test_parts_file_under_repository_is_loaded(self):
        (self.root / "dev/tests").mkdir(parents=True)
        parts_file = self.root / "dev/tests/test_license_files.py"
        parts_file.write_text('PARTS = {"inside": None}', encoding="utf-8")
        self.assertEqual(checker.load_parts(self.root), {"inside": None})

    def test_registry_requires_a_license_source(self):
        self.manifest("pyproject.toml", '[project]\ndependencies=["lib"]')
        (self.records / "dependency-licenses.json").write_text('[{"package":"lib","license":"MIT"}]')
        problems, _ = self.check()
        self.assertEqual(len(problems), 1)
        self.assertIn("dependency-licenses.json", problems[0])

    def test_broken_registry_and_broken_manifest_are_two_problems(self):
        (self.records / "dependency-licenses.json").write_text("{")
        self.manifest("pyproject.toml", "{")
        problems, _ = self.check()
        self.assertEqual(sorted(problems), [
            "apps/platform_core/pyproject.toml: unreadable or invalid",
            "dev/licenses/dependency-licenses.json: unreadable or invalid",
        ])

    def test_decision_cannot_replace_missing_registry_entry(self):
        self.manifest("pyproject.toml", '[project]\ndependencies=["lib"]')
        self.decisions([dict(part=self.part, package="lib", license="unverified", status="karar bekliyor")])
        problems, pending = self.check()
        self.assertIn("missing registry entry", " ".join(problems))
        self.assertEqual(pending, 0)

    def test_part_license_comes_from_parts(self):
        self.part = "apps/hrms_tr"
        (self.root / self.part).mkdir(parents=True)
        self.manifest("pyproject.toml", '[project]\ndependencies=["lib"]')
        self.registry(lib="GPL-3.0-only")
        self.assertEqual(self.check(), ([], 0))

    def test_variable_name_is_one_problem(self):
        self.manifest("pyproject.toml", """
[project]
dependencies = ["${py.name}[extra] >= 1", "pinned >= ${py.version}", "fork @ file:///${HOME}/fork", "absent"]
[tool.bench.frappe-dependencies]
"${app.name}" = "anything"
""")
        # Registry rows written like the variable names are not reported as unused.
        self.registry(**{"${py.name}": "MIT", "${app.name}": "MIT", "pinned": "MIT", "fork": "MIT"})
        problems, pending = self.check()
        self.assertEqual(sorted(problems), sorted([
            f"{self.part}: ${{py.name}}: unresolved variable",
            f"{self.part}: ${{app.name}}: unresolved variable",
            f"{self.part}: absent: missing registry entry",
        ]))
        self.assertEqual(pending, 0)

    def test_python_name_is_matched_in_full(self):
        self.manifest("pyproject.toml", '[project]\ndependencies=["requests/extra"]')
        self.registry(requests="MIT")
        problems, _ = self.check()
        self.assertEqual(sorted(problems), [
            f"{self.part}: requests/extra: missing registry entry",
            "requests: unused registry entry",
        ])

    def test_frappe_dependency_that_is_not_text_is_one_problem(self):
        self.manifest("pyproject.toml", '[tool.bench.frappe-dependencies]\nframework = true')
        self.registry(framework="MIT")
        problems, _ = self.check()
        self.assertEqual(problems, [f"{self.part}/pyproject.toml: unreadable or invalid"])

    def test_python_dependency_that_is_not_text_is_one_problem(self):
        self.manifest("pyproject.toml", '[project]\ndependencies=["lib", true]')
        self.registry(lib="MIT")
        problems, _ = self.check()
        self.assertEqual(problems, [f"{self.part}/pyproject.toml: unreadable or invalid"])

    def test_python_requirement_without_name_is_one_problem(self):
        self.manifest("pyproject.toml", '[project]\ndependencies=["lib", ">= 1"]')
        self.registry(lib="MIT")
        problems, _ = self.check()
        self.assertEqual(problems, [f"{self.part}/pyproject.toml: unreadable or invalid"])

    def test_python_requirement_with_stray_word_is_one_problem(self):
        self.manifest("pyproject.toml", '[project]\ndependencies=["requests urllib3"]')
        self.registry(requests="MIT")
        problems, _ = self.check()
        self.assertEqual(problems, [f"{self.part}/pyproject.toml: unreadable or invalid"])

    def test_python_requirement_separators_pass(self):
        lines = ["requests >= 2", "fork @ file:///fixture", "pkg[extra]>=1", 'pkg ; python_version < "3.12"']
        for line in lines:
            with self.subTest(line=line):
                self.manifest("pyproject.toml", "[project]\ndependencies=" + json.dumps([line]))
                self.registry(**{line.split()[0].split("[")[0]: "MIT"})
                self.assertEqual(self.check(), ([], 0))

    def test_frappe_dependency_without_name_is_one_problem(self):
        self.manifest("pyproject.toml", '[tool.bench.frappe-dependencies]\n" " = "*"')
        problems, _ = self.check()
        self.assertEqual(problems, [f"{self.part}/pyproject.toml: unreadable or invalid"])

    def run_main(self, output):
        """Run a copy of the checker so its repository root is the fixture folder."""
        for source in (CHECK, CHECK.parents[1] / "tests/test_license_files.py"):
            target = self.root / source.relative_to(CHECK.parents[2])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as exit_status:
            runpy.run_path(str(self.records / "check_dependencies.py"), run_name="__main__")
        self.assertEqual(exit_status.exception.code, 1)

    def test_name_that_output_cannot_encode_is_escaped(self):
        self.manifest("pyproject.toml", '[project]\ndependencies=["çiğ"]')
        self.registry(**{"çiğ": "unverified"})
        stream = io.BytesIO()
        output = io.TextIOWrapper(stream, encoding="ascii")
        self.run_main(output)
        output.flush()
        self.assertEqual(stream.getvalue().decode("ascii").splitlines(),
                         [f"{self.part}: \\xe7i\\u011f: unverified: decision required",
                          "Karar bekleyen: 0"])

    def test_parts_module_loads_without_bytecode(self):
        flags = []
        original = SourceFileLoader.get_code

        def record(loader, fullname):
            if fullname == "license_files":
                flags.append(sys.dont_write_bytecode)
            return original(loader, fullname)

        copy_spec = importlib.util.spec_from_file_location("check_dependencies_copy", CHECK)
        copy = importlib.util.module_from_spec(copy_spec)
        with patch.object(sys, "dont_write_bytecode", False), \
                patch.object(SourceFileLoader, "get_code", record):
            copy_spec.loader.exec_module(copy)
            self.assertFalse(sys.dont_write_bytecode)
        self.assertEqual(flags, [True])
