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

    def failing_manifest(self, error):
        """Fail reads of this fixture's package.json only. Other paths read normally."""
        target = self.root / self.part / "package.json"
        original = checker.Path.read_text

        def read(path, *args, **kwargs):
            if path == target:
                raise error
            return original(path, *args, **kwargs)

        return patch.object(checker.Path, "read_text", read)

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

    def test_npm_reads_only_direct_lock_entries(self):
        self.manifest("package.json", '{"dependencies":{"lib":"*"},"devDependencies":{"@org/test":"*"}}')
        self.manifest("package-lock.json", json.dumps({"packages": {
            "node_modules/lib": {"license": "MIT"}, "node_modules/@org/test": {"license": "Apache-2.0"},
            "node_modules/unused": {"license": "unverified"}}}))
        self.assertEqual(self.check(), ([], 0))
        self.registry(lib="MIT")
        self.assertEqual(len(self.check()[0]), 1)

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

    def test_absent_lock_license_is_unverified(self):
        self.manifest("package.json", '{"dependencies":{"lib":"*"}}')
        self.manifest("package-lock.json", '{"packages":{"node_modules/lib":{}}}')
        self.assertIn("unverified", " ".join(self.check()[0]))

    def test_broken_manifest_is_one_problem(self):
        for name in ("package.json", "pyproject.toml"):
            with self.subTest(name=name):
                self.manifest(name, "{")
                problems, _ = self.check()
                self.assertEqual(len(problems), 1)
                self.assertIn(name, problems[0])
                (self.root / self.part / name).unlink()

    def test_unreadable_manifest_is_one_problem(self):
        self.manifest("package.json", "{}")
        with self.failing_manifest(PermissionError):
            problems, _ = self.check()
        self.assertEqual(len(problems), 1)
        self.assertIn("package.json", problems[0])

    def test_registry_requires_a_license_source(self):
        self.manifest("pyproject.toml", '[project]\ndependencies=["lib"]')
        (self.records / "dependency-licenses.json").write_text('[{"package":"lib","license":"MIT"}]')
        problems, _ = self.check()
        self.assertEqual(len(problems), 1)
        self.assertIn("dependency-licenses.json", problems[0])

    def test_broken_registry_and_broken_manifest_are_two_problems(self):
        (self.records / "dependency-licenses.json").write_text("{")
        self.manifest("package.json", "{")
        problems, _ = self.check()
        self.assertEqual(sorted(problems), [
            "apps/platform_core/package.json: unreadable or invalid",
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

    def test_invalid_lock_is_one_problem(self):
        self.manifest("package.json", '{"devDependencies":{"lib":"1","other":"2"}}')
        self.manifest("package-lock.json", "{")
        problems, _ = self.check()
        self.assertEqual(len(problems), 1)
        self.assertIn("package-lock.json", problems[0])

    def test_lock_license_that_is_not_text_is_one_problem(self):
        self.manifest("package.json", '{"dependencies":{"lib":"*"}}')
        for spdx in (None, 0, [], {}, False, ["MIT"]):
            with self.subTest(spdx=spdx):
                self.manifest("package-lock.json", json.dumps({"packages": {"node_modules/lib": {"license": spdx}}}))
                problems, _ = self.check()
                self.assertEqual(len(problems), 1)
                self.assertIn("package-lock.json", problems[0])
                self.assertNotIn("unverified", problems[0])

    def test_variable_name_is_one_problem_in_every_reader(self):
        self.manifest("pyproject.toml", """
[project]
dependencies = ["${py.name}[extra] >= 1", "pinned >= ${py.version}", "fork @ file:///${HOME}/fork", "absent"]
[tool.bench.frappe-dependencies]
"${app.name}" = "anything"
""")
        self.manifest("package.json", '{"dependencies":{"${npm.name}":"*","plain":"*"}}')
        self.manifest("package-lock.json", json.dumps({"packages": {
            "node_modules/${npm.name}": {"license": "MIT"}, "node_modules/plain": {"license": "AGPL-3.0"}}}))
        # Registry rows written like the variable names are not reported as unused.
        self.registry(**{"${py.name}": "MIT", "${app.name}": "MIT", "pinned": "MIT", "fork": "MIT"})
        problems, pending = self.check()
        self.assertEqual(sorted(problems), sorted([
            f"{self.part}: ${{py.name}}: unresolved variable",
            f"{self.part}: ${{app.name}}: unresolved variable",
            f"{self.part}: ${{npm.name}}: unresolved variable",
            f"{self.part}: absent: missing registry entry",
            f"{self.part}: plain: AGPL-3.0: decision required",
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

    def test_npm_variables_are_reported_with_a_broken_lock(self):
        self.manifest("package.json", '{"dependencies":{"${one.name}":"*","${two.name}":"*","plain":"*"}}')
        self.manifest("package-lock.json", "{")
        problems, _ = self.check()
        self.assertEqual(sorted(problems), sorted([
            f"{self.part}: ${{one.name}}: unresolved variable",
            f"{self.part}: ${{two.name}}: unresolved variable",
            f"{self.part}/package-lock.json: unreadable or invalid",
        ]))

    def test_manifest_is_read_directly(self):
        self.manifest("package.json", "{}")
        self.manifest("pyproject.toml", '[project]\ndependencies=[]')
        # The checker must not ask whether the file exists before reading it.
        with patch.object(checker.Path, "exists", side_effect=AssertionError("exists called")):
            self.assertEqual(self.check(), ([], 0))
        with self.failing_manifest(FileNotFoundError):
            self.assertEqual(self.check(), ([], 0))
        with self.failing_manifest(IsADirectoryError):
            problems, _ = self.check()
        self.assertEqual(problems, ["apps/platform_core/package.json: unreadable or invalid"])

    def test_missing_lock_with_direct_dependency_is_one_problem(self):
        self.manifest("package.json", '{"dependencies":{"lib":"*"}}')
        problems, _ = self.check()
        self.assertEqual(problems, ["apps/platform_core/package-lock.json: unreadable or invalid"])

    def test_deeply_nested_json_is_one_problem(self):
        self.manifest("package.json", "[" * 200000 + "]" * 200000)
        problems, _ = self.check()
        self.assertEqual(problems, ["apps/platform_core/package.json: unreadable or invalid"])

    def test_npm_dependency_that_is_not_text_is_one_problem(self):
        self.manifest("package.json", '{"dependencies":{"lib":1}}')
        self.manifest("package-lock.json", json.dumps({"packages": {"node_modules/lib": {"license": "MIT"}}}))
        problems, _ = self.check()
        self.assertEqual(problems, ["apps/platform_core/package.json: unreadable or invalid"])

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

    def test_json_constant_outside_dependencies_is_one_problem(self):
        self.manifest("package.json", '{"dependencies":{"lib":"*"},"extra":NaN}')
        self.manifest("package-lock.json", json.dumps({"packages": {"node_modules/lib": {"license": "MIT"}}}))
        problems, _ = self.check()
        self.assertEqual(problems, [f"{self.part}/package.json: unreadable or invalid"])

    def test_json_duplicate_key_is_one_problem(self):
        self.manifest("package.json", '{"dependencies":{"lib":"*"},"dependencies":{}}')
        self.manifest("package-lock.json", json.dumps({"packages": {"node_modules/lib": {"license": "MIT"}}}))
        problems, _ = self.check()
        self.assertEqual(problems, [f"{self.part}/package.json: unreadable or invalid"])

    def test_line_break_in_name_prints_one_line(self):
        self.manifest("package.json", json.dumps({"dependencies": {"li\r\nb": "*"}}))
        self.manifest("package-lock.json", json.dumps({"packages": {"node_modules/li\r\nb": {}}}))
        output = io.StringIO()
        self.run_main(output)
        self.assertEqual(output.getvalue().splitlines(),
                         [f"{self.part}: li\\r\\nb: unverified: decision required", "Karar bekleyen: 0"])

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

    def test_npm_dependency_without_name_is_one_problem(self):
        for blank in ("", " "):
            with self.subTest(name=blank):
                self.manifest("package.json", json.dumps({"dependencies": {"lib": "*", blank: "*"}}))
                self.manifest("package-lock.json", json.dumps({"packages": {
                    "node_modules/lib": {"license": "MIT"}}}))
                problems, _ = self.check()
                self.assertEqual(problems, [f"{self.part}/package.json: unreadable or invalid"])

    def test_separator_and_direction_characters_print_one_line(self):
        name = "a\u2028b\x85c\nd\u202ee"
        self.manifest("package.json", json.dumps({"dependencies": {name: "*"}}))
        self.manifest("package-lock.json", json.dumps({"packages": {f"node_modules/{name}": {}}}))
        output = io.StringIO()
        self.run_main(output)
        self.assertEqual(output.getvalue().splitlines(),
                         [f"{self.part}: a\\u2028b\\x85c\\nd\\u202ee: unverified: decision required",
                          "Karar bekleyen: 0"])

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
