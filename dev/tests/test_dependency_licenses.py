# SPDX-License-Identifier: MIT
"""Exercise the G-118 dependency check against isolated repository files."""

import importlib.util
import json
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
        with patch.object(checker.Path, "read_bytes", side_effect=PermissionError):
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
