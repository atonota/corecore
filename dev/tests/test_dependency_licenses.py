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

    def failing_pom(self, error):
        """Fail reads of this fixture's pom.xml only. Other paths read normally."""
        target = self.root / self.part / "pom.xml"
        original = checker.Path.read_bytes

        def read(path):
            if path == target:
                raise error
            return original(path)

        return patch.object(checker.Path, "read_bytes", read)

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

    def test_maven_direct_coordinates(self):
        self.manifest("pom.xml", """<project xmlns="urn:pom"><dependencies><dependency>
          <groupId>org.example</groupId><artifactId>lib</artifactId></dependency></dependencies>
          <dependencyManagement><dependencies><dependency/></dependencies></dependencyManagement></project>""")
        self.registry(**{"org.example:lib": "Apache-2.0"})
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
        for name in ("package.json", "pyproject.toml", "pom.xml"):
            with self.subTest(name=name):
                self.manifest(name, "{")
                problems, _ = self.check()
                self.assertEqual(len(problems), 1)
                self.assertIn(name, problems[0])
                (self.root / self.part / name).unlink()

    def test_unreadable_manifest_is_one_problem(self):
        self.manifest("pom.xml", "<project/>")
        with self.failing_pom(PermissionError):
            problems, _ = self.check()
        self.assertEqual(len(problems), 1)
        self.assertIn("pom.xml", problems[0])

    def test_registry_requires_a_license_source(self):
        self.manifest("pyproject.toml", '[project]\ndependencies=["lib"]')
        (self.records / "dependency-licenses.json").write_text('[{"package":"lib","license":"MIT"}]')
        problems, _ = self.check()
        self.assertEqual(len(problems), 1)
        self.assertIn("dependency-licenses.json", problems[0])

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

    def test_maven_doctype_or_entity_is_one_problem(self):
        bodies = (
            '<!DOCTYPE project><project/>',
            '<!DOCTYPE project [<!ENTITY lib "x">]><project/>',
            '<!DOCTYPE project SYSTEM "file:///fixture"><project/>',
        )
        for body in bodies:
            with self.subTest(body=body):
                self.manifest("pom.xml", body)
                problems, _ = self.check()
                self.assertEqual(len(problems), 1)
                self.assertIn("pom.xml", problems[0])

    def test_maven_profile_dependencies_are_direct(self):
        self.manifest("pom.xml", """<?xml version="1.0" encoding="UTF-8"?>
<project><profiles><profile><dependencies><dependency>
  <groupId>org.example</groupId><artifactId>extra</artifactId></dependency></dependencies>
  </profile></profiles></project>""")
        self.registry(**{"org.example:extra": "MIT"})
        self.assertEqual(self.check(), ([], 0))

    def test_lock_license_that_is_not_text_is_one_problem(self):
        self.manifest("package.json", '{"dependencies":{"lib":"*"}}')
        for spdx in (None, 0, [], {}, False, ["MIT"]):
            with self.subTest(spdx=spdx):
                self.manifest("package-lock.json", json.dumps({"packages": {"node_modules/lib": {"license": spdx}}}))
                problems, _ = self.check()
                self.assertEqual(len(problems), 1)
                self.assertIn("package-lock.json", problems[0])
                self.assertNotIn("unverified", problems[0])

    def test_maven_variable_name_is_one_problem(self):
        self.manifest("pom.xml", """<project><dependencies><dependency>
          <groupId>${project.groupId}</groupId><artifactId>lib</artifactId></dependency><dependency>
          <groupId>org.example</groupId><artifactId>${lib.name}</artifactId></dependency></dependencies></project>""")
        problems, _ = self.check()
        self.assertEqual(len(problems), 2)
        self.assertTrue(all("${" in line and "missing registry entry" not in line for line in problems))
        # A registry row with the literal variable text must not satisfy the check.
        self.registry(**{"${project.groupId}:lib": "MIT", "org.example:${lib.name}": "MIT"})
        problems, _ = self.check()
        self.assertIn("${project.groupId}:lib: unresolved variable", " ".join(problems))
        self.assertIn("org.example:${lib.name}: unresolved variable", " ".join(problems))

    def test_variable_name_is_one_problem_in_every_reader(self):
        self.manifest("pyproject.toml", """
[project]
dependencies = ["${py.name}[extra] >= 1", "pinned >= ${py.version}", "fork @ file:///${HOME}/fork", "absent"]
[tool.bench.frappe-dependencies]
"${app.name}" = "anything"
""")
        self.manifest("pom.xml", """<project><dependencies><dependency>
          <groupId>${maven.group}</groupId><artifactId>lib</artifactId></dependency><dependency>
          <groupId>org.example</groupId><artifactId>lib</artifactId></dependency></dependencies></project>""")
        self.manifest("package.json", '{"dependencies":{"${npm.name}":"*","plain":"*"}}')
        self.manifest("package-lock.json", json.dumps({"packages": {
            "node_modules/${npm.name}": {"license": "MIT"}, "node_modules/plain": {"license": "AGPL-3.0"}}}))
        # Registry rows written like the variable names are not reported as unused.
        self.registry(**{"${py.name}": "MIT", "${app.name}": "MIT", "${maven.group}:lib": "MIT",
                         "pinned": "MIT", "fork": "MIT", "org.example:lib": "GPL-3.0-only"})
        problems, pending = self.check()
        self.assertEqual(sorted(problems), sorted([
            f"{self.part}: ${{py.name}}: unresolved variable",
            f"{self.part}: ${{app.name}}: unresolved variable",
            f"{self.part}: ${{maven.group}}:lib: unresolved variable",
            f"{self.part}: ${{npm.name}}: unresolved variable",
            f"{self.part}: absent: missing registry entry",
            f"{self.part}: org.example:lib: GPL-3.0-only: decision required",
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
        self.manifest("pom.xml", "<project/>")
        self.manifest("pyproject.toml", '[project]\ndependencies=[]')
        # The checker must not ask whether the file exists before reading it.
        with patch.object(checker.Path, "exists", side_effect=AssertionError("exists called")):
            self.assertEqual(self.check(), ([], 0))
        with self.failing_pom(FileNotFoundError):
            self.assertEqual(self.check(), ([], 0))
        with self.failing_pom(IsADirectoryError):
            problems, _ = self.check()
        self.assertEqual(problems, ["apps/platform_core/pom.xml: unreadable or invalid"])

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

    def test_maven_unknown_encoding_is_one_problem_and_check_continues(self):
        self.manifest("pom.xml", '<?xml version="1.0" encoding="x-unknown-fixture"?><project/>')
        self.manifest("pyproject.toml", '[project]\ndependencies=["absent"]')
        problems, _ = self.check()
        self.assertEqual(sorted(problems), sorted([
            f"{self.part}/pom.xml: unreadable or invalid",
            f"{self.part}: absent: missing registry entry",
        ]))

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

    def test_maven_repeated_coordinate_is_one_problem(self):
        self.manifest("pom.xml", """<project><dependencies><dependency><groupId>org.example</groupId>
          <artifactId>lib</artifactId><artifactId>other</artifactId></dependency></dependencies></project>""")
        self.registry(**{"org.example:lib": "MIT", "org.example:other": "MIT"})
        problems, _ = self.check()
        self.assertEqual(problems, [f"{self.part}/pom.xml: unreadable or invalid"])

    def test_line_break_in_name_prints_one_line(self):
        self.manifest("pom.xml", """<project><dependencies><dependency><groupId>org.example</groupId>
          <artifactId>li&#13;&#10;b</artifactId></dependency></dependencies></project>""")
        self.registry(**{"org.example:li\r\nb": "unverified"})
        output = io.StringIO()
        self.run_main(output)
        self.assertEqual(output.getvalue().splitlines(),
                         [f"{self.part}: org.example:li\\r\\nb: unverified: decision required", "Karar bekleyen: 0"])

    def run_main(self, output):
        """Run a copy of the checker so its repository root is the fixture folder."""
        for source in (CHECK, CHECK.parents[1] / "tests/test_license_files.py"):
            target = self.root / source.relative_to(CHECK.parents[2])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as exit_status:
            runpy.run_path(str(self.records / "check_dependencies.py"), run_name="__main__")
        self.assertEqual(exit_status.exception.code, 1)

    def test_maven_element_inside_coordinate_is_one_problem(self):
        self.manifest("pom.xml", """<project><dependencies><dependency><groupId>org.example</groupId>
          <artifactId>li<inner>x</inner>b</artifactId></dependency></dependencies></project>""")
        self.registry(**{"org.example:lib": "MIT", "org.example:lixb": "MIT"})
        problems, _ = self.check()
        self.assertEqual(problems, [f"{self.part}/pom.xml: unreadable or invalid"])

    def test_maven_coordinate_text_chunks_still_join(self):
        self.manifest("pom.xml", """<project><dependencies><dependency><groupId>org.example</groupId>
          <artifactId>li<![CDATA[b]]>&amp;x</artifactId></dependency></dependencies></project>""")
        self.registry(**{"org.example:lib&x": "MIT"})
        problems, _ = self.check()
        self.assertEqual(problems, [])

    def test_maven_other_structure_inside_coordinate_is_one_problem(self):
        bodies = {
            "comment": "<artifactId>li<!-- note -->b</artifactId>",
            "instruction": "<artifactId>li<?note x?>b</artifactId>",
            "attribute": '<artifactId kind="x">lib</artifactId>',
            "foreign namespace": '<other:artifactId xmlns:other="urn:other">lib</other:artifactId>',
            "foreign sibling": '<artifactId>lib</artifactId><other:note xmlns:other="urn:other"/>',
        }
        for label, field in bodies.items():
            with self.subTest(label):
                self.manifest("pom.xml", f"""<project xmlns="urn:pom"><dependencies><dependency>
                  <groupId>org.example</groupId>{field}</dependency></dependencies></project>""")
                self.registry(**{"org.example:lib": "MIT"})
                problems, _ = self.check()
                self.assertEqual(problems, [f"{self.part}/pom.xml: unreadable or invalid"])

    def test_name_that_output_cannot_encode_is_escaped(self):
        self.manifest("pom.xml", """<project><dependencies><dependency><groupId>org.example</groupId>
          <artifactId>çiğ&#10;</artifactId></dependency></dependencies></project>""")
        self.registry(**{"org.example:çiğ": "unverified"})
        stream = io.BytesIO()
        output = io.TextIOWrapper(stream, encoding="ascii")
        self.run_main(output)
        output.flush()
        self.assertEqual(stream.getvalue().decode("ascii").splitlines(),
                         [f"{self.part}: org.example:\\xe7i\\u011f: unverified: decision required",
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
