"""Exercise the gate through its public command with isolated fake apps."""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from forbidden_name import git_output
from test_gate_endpoints import EndpointChecks
from test_gate_scheduler import SchedulerChecks
from test_gate_support import APP, COMMAND, CONTRACT, DOCTYPE, GATE, READ_REGISTRATION, SCRATCH  # noqa: F401
from test_gate_tools import ToolChecks
from test_gate_website_user import WebsiteUserChecks


class GateTests(SchedulerChecks, WebsiteUserChecks, EndpointChecks, ToolChecks, unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=SCRATCH if SCRATCH.is_dir() else None)
        self.addCleanup(temporary.cleanup)
        self.repository = Path(temporary.name).resolve()
        subprocess.run(["git", "init", "--quiet", self.repository], check=True)
        self.root = self.repository
        self.write(f"{APP}/__init__.py", "")
        self.write(f"{APP}/hooks.py", 'app_name = "sample_app"\n')

    def write(self, path, content):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(textwrap.dedent(content).lstrip("\n"), encoding="utf-8")

    def scan(self, *rules, distinct=False):
        result = subprocess.run(
            [sys.executable, "-B", str(GATE), "--root", str(self.root), "--json"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, int(bool(rules)), result.stderr)
        self.assertTrue(result.stdout, result.stderr)
        violations = json.loads(result.stdout)["findings"]
        found = [violation["rule"] for violation in violations]
        if distinct:
            self.assertEqual(set(found), set(rules), violations)
        else:
            self.assertCountEqual(found, rules, violations)
        for item in violations:
            self.assertTrue(item["message"])
            self.assertFalse(Path(item["path"]).is_absolute())
            file = self.root / item["path"]
            if item["rule"] == "input":
                continue
            self.assertTrue(file.is_file(), item)
            self.assertLessEqual(1, item["line"], item)
            self.assertLessEqual(item["line"], len(file.read_text().splitlines()), item)
        return violations

    def finding(self, violations, rule):
        (found,) = (violation for violation in violations if violation["rule"] == rule)
        return found

    def write_doctype(self, description, field_description):
        document = {
            "doctype": "DocType",
            "name": "Contact Card",
            "description": description,
            "fields": [
                {"fieldtype": "Section Break", "fieldname": "section"},
                {"fieldtype": "Column Break", "fieldname": "column"},
                {"fieldtype": "Tab Break", "fieldname": "tab"},
                {"fieldtype": "Data", "fieldname": "label", "description": field_description},
            ],
        }
        self.write(DOCTYPE, json.dumps(document, indent=2))

    def write_contract(self, function="run", summary='"Read a card"', description="Read a card."):
        self.write(
            CONTRACT,
            f"""
            openapi: 3.1.0
            info:
              title: Contact Cards
              version: 1.0.0
            paths:
              /api/method/sample_app.api.{function}:
                post:
                  operationId: readCard
                  summary: {summary}
                  description: |
                    {description}
                  responses:
                    '200':
                      description: OK
            """,
        )

    def test_doctype_and_field_descriptions(self):
        self.write_doctype("A contact card.", "The card label.")
        self.scan()
        self.write_doctype(" ", None)
        violations = self.scan("doctype", "doctype")
        self.assertEqual({item["path"] for item in violations}, {DOCTYPE})
        self.assertEqual(len({item["line"] for item in violations}), 2)

    def test_whitelisted_endpoint_and_contract_match_in_both_directions(self):
        self.write(
            f"{APP}/api.py",
            """
            import frappe

            @frappe.whitelist(methods=["POST"])
            def run():
                return {}
            """,
        )
        self.scan("endpoint")
        self.write_contract()
        self.scan()
        self.write_contract(function="missing")
        self.scan("endpoint", "endpoint")

    def test_contract_operation_needs_summary_and_description(self):
        self.write(
            f"{APP}/api.py",
            """
            import frappe

            @frappe.whitelist()
            def run():
                return {}
            """,
        )
        self.write_contract()
        self.scan()
        for summary, description in [('""', "Read a card."), ('"Read a card"', "")]:
            with self.subTest(summary=summary, description=description):
                self.write_contract(summary=summary, description=description)
                self.scan("endpoint")

    def test_provider_imports(self):
        path = f"{APP}/provider.py"
        self.write(path, "from urllib import request\n# import openai\n")
        self.scan()
        self.write(path, "import openai as sdk\nfrom google import generativeai\n")
        self.scan("provider", "provider")

    def test_model_names_in_code_and_fixtures(self):
        self.write(
            f"{APP}/tests/test_provider.py",
            'from unittest import TestCase\nclass Sample(TestCase):\n    MODEL = "gpt-4o-synthetic"\n',
        )
        self.write(f"{APP}/provider.py", 'PROVIDER_ID = "provider-id"\n')
        self.scan()
        self.write(f"{APP}/provider.py", 'MODEL = "gpt-4o"\n')
        self.scan("model")

    def test_compiled_python_and_tracked_frappe_fail(self):
        # AJA-4232 path C: the gate cannot read compiled files or a committed frappe tree.
        compiled = self.root / APP / "__pycache__" / "jobs.cpython-314.pyc"
        compiled.parent.mkdir(parents=True)
        compiled.write_bytes(b"\x00\x00")
        self.scan("bytecode")
        compiled.unlink()
        self.scan()
        self.write("apps/frappe/frappe/__init__.py", '__version__ = "16.56.0"\n')
        self.scan()
        git_output(self.root, "add", "-f", "apps/frappe")
        self.scan("frappe-tracked")

    def test_forbidden_name_in_tracked_contents_and_paths(self):
        name = "".join(map(chr, (99, 114, 111, 110, 104, 114)))
        spelling = "._- ".join(name.upper())
        tracked = self.repository / "guide.txt"
        tracked.write_text(f"Heading\n{spelling}\n", encoding="utf-8")
        nested = self.repository / name
        nested.mkdir()
        (nested / "readme.txt").write_text("Example", encoding="utf-8")
        (self.repository / "untracked.txt").write_text(name, encoding="utf-8")
        self.scan()
        subprocess.run(["git", "add", "--", tracked, nested], cwd=self.repository, check=True)
        result = subprocess.run(
            [sys.executable, "-B", str(GATE), "--root", str(self.root), "--json"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn(name, result.stdout.lower())
        self.assertNotIn(spelling, result.stdout)
        findings = json.loads(result.stdout)["findings"]
        self.assertEqual([finding["rule"] for finding in findings], ["forbidden-name"] * 2)
        self.assertIn(("guide.txt", 2), {(finding["path"], finding["line"]) for finding in findings})

    def test_sql_scope_follows_module_policy_through_rename(self):
        sql = 'import frappe\n\nfrappe.db.sql("SELECT 1")\n'
        for module, policy in (
            ("ai", "module-boundaries.json"),
            ("ai", "module-boundaries.json"),
        ):
            with self.subTest(module=module):
                self.write(
                    f"dev/{policy}",
                    json.dumps({"path_owners": {"sample_app.api.ai": f"sample_app.{module}"}}),
                )
                self.write(
                    f"{APP}/{module}/tests/test_setup.py",
                    "from unittest import TestCase\nimport frappe\n"
                    "class Setup(TestCase):\n    def test_setup(self):\n"
                    "        frappe.db.sql('SELECT 1')\n",
                )
                path = f"{APP}/{module}/read_card.py"
                self.write(path, sql)
                try:
                    findings = self.scan("sql")
                    self.assertEqual(findings[0]["path"], path)
                finally:
                    (self.root / path).unlink()
                    (self.root / "dev" / policy).unlink()

    def test_duplicate_decision_number_reports_later_note(self):
        self.write("docs/decisions/0010-one.md", "# One")
        self.write("docs/decisions/0010-two.MD", "# Two")
        self.write("docs/decisions/00101-three.md", "# Three")
        self.write("docs/decisions/0011-four.md", "# Four")
        self.write("docs/elsewhere/0010-other.md", "# Elsewhere")
        (finding,) = self.scan("decision-number")
        self.assertEqual(finding["path"], "docs/decisions/0010-two.MD")
        self.assertIn("0010-one.md", finding["message"])

    def write_naming_findings(self, *rules):
        records = [
            {"path": f"{APP}/hooks.py", "line": 1, "rule": rule, "message": f"Review {rule}."}
            for rule in rules
        ]
        self.write(
            "dev/naming/check_names.py",
            f"print({json.dumps(records)!r})\nraise SystemExit({int(bool(records))})",
        )

    def run_gate(self, *args):
        return subprocess.run(
            [sys.executable, "-B", GATE, "--root", self.root, *args], capture_output=True, text=True
        )

    def test_naming_advisory_preserves_findings_without_failing_gate(self):
        self.write("dev/naming/enforcement.json", '{"mode": "advisory"}')
        self.write_naming_findings("legacy-name", "source-text")
        result = self.run_gate("--json")
        self.assertEqual(result.returncode, 0, result.stdout)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["checks"]["naming"], "warn")
        self.assertEqual(payload["checks"]["naming_mode"], "advisory")
        self.assertEqual(payload["checks"]["naming_mode_source"], "file")
        self.assertEqual(
            [(finding["rule"], finding["severity"]) for finding in payload["findings"]],
            [("naming.legacy-name", "warning"), ("naming.source-text", "warning")],
        )
        self.write("docs/decisions/0010-first.md", "# First")
        self.write("docs/decisions/0010-second.md", "# Second")
        self.assertEqual(self.run_gate("--json").returncode, 1)

    def test_reports_turkish_output_in_extensionless_python_cli(self):
        checker = COMMAND.parents[1] / "naming/check_names.py"
        self.write("dev/naming/check_names.py", checker.read_text(encoding="utf-8"))
        self.write("dev/naming/rename-map.json", "[]")
        self.write("dev/bin/dev-resources", '#!/usr/bin/env python3\nprint("| Bağlam | Durum |")\n')
        subprocess.run(["git", "-C", str(self.repository), "add", "."], check=True)

        result = self.run_gate("--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        findings = json.loads(result.stdout)["findings"]
        self.assertEqual([item["rule"] for item in findings], ["naming.source-text"])
        (finding,) = findings
        self.assertEqual(finding["path"], "dev/bin/dev-resources")
        self.assertEqual(finding["line"], 2)
        self.assertEqual(finding["severity"], "warning")

    def test_naming_checker_scans_gate_root_when_root_is_repository(self):
        # The backend repository root is the Git top level. The checker must scan it, not its parent.
        subprocess.run(["git", "-C", str(self.root), "init", "--quiet"], check=True)
        checker = COMMAND.parents[1] / "naming/check_names.py"
        self.write("dev/naming/check_names.py", checker.read_text(encoding="utf-8"))
        self.write("dev/naming/rename-map.json", "[]")
        self.write("dev/bin/dev-resources", '#!/usr/bin/env python3\nprint("| Bağlam | Durum |")\n')
        subprocess.run(["git", "-C", str(self.root), "add", "."], check=True)

        gate_run = self.run_gate("--json")
        self.assertEqual(gate_run.returncode, 0, gate_run.stdout)
        payload = json.loads(gate_run.stdout)
        self.assertEqual(payload["checks"]["naming"], "warn")
        self.assertEqual(
            [(finding["rule"], finding["path"]) for finding in payload["findings"]],
            [("naming.source-text", "dev/bin/dev-resources")],
        )

    def test_naming_enforce_blocks_only_four_rule_codes(self):
        policy_path = "dev/naming/enforcement.json"
        self.write(policy_path, (COMMAND.parents[2] / policy_path).read_text(encoding="utf-8"))
        blocking = ("legacy-name", "module-name", "translation-binding", "turkish-name")
        for rule in blocking:
            with self.subTest(rule=rule):
                self.write_naming_findings(rule, "source-text")
                result = self.run_gate("--json")
                self.assertEqual(result.returncode, 1, result.stdout)
                payload = json.loads(result.stdout)
                self.assertEqual(payload["checks"]["naming_mode"], "enforce")
                self.assertEqual(payload["checks"]["naming"], "fail")
                severity = {finding["rule"]: finding["severity"] for finding in payload["findings"]}
                self.assertEqual(severity, {f"naming.{rule}": "error", "naming.source-text": "warning"})
        for warning_rules in [(), ("source-text",)]:
            with self.subTest(warnings=warning_rules):
                self.write_naming_findings(*warning_rules)
                result = self.run_gate("--json")
                self.assertEqual(result.returncode, 0, result.stdout)
                payload = json.loads(result.stdout)
                self.assertEqual(payload["checks"]["naming_mode"], "enforce")
                self.assertEqual(payload["checks"]["naming"], "warn" if warning_rules else "pass")
                self.assertEqual(
                    [(finding["rule"], finding["severity"]) for finding in payload["findings"]],
                    [(f"naming.{rule}", "warning") for rule in warning_rules],
                )

    def test_naming_defaults_to_advisory_and_reports_missing_policy(self):
        self.write_naming_findings("module-name")
        result = self.run_gate("--json")
        self.assertEqual(result.returncode, 0, result.stdout)
        checks = json.loads(result.stdout)["checks"]
        self.assertEqual(checks["naming_mode"], "advisory")
        self.assertEqual(checks["naming_mode_source"], "default")
        text_result = self.run_gate()
        self.assertEqual(text_result.returncode, 0, text_result.stderr)
        self.assertIn("enforcement.json missing", text_result.stderr)
        self.assertIn("Warning: ", text_result.stdout)

    def test_invalid_naming_mode_is_a_configuration_error(self):
        self.write("dev/naming/enforcement.json", '{"mode": "typo"}')
        result = self.run_gate("--json")
        self.assertEqual(result.returncode, 1, result.stdout)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["checks"]["naming_mode_source"], "invalid")
        self.assertEqual([finding["rule"] for finding in payload["findings"]], ["naming-config"])

    def test_missing_naming_checker_reports_not_run(self):
        result = subprocess.run(
            [sys.executable, "-B", GATE, "--root", self.root, "--json"], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "findings": [],
                "checks": {
                    "naming": "not_run",
                    "naming_mode": "advisory",
                    "naming_mode_source": "default",
                    "translation_core": "not_run",
                    "sdk_source_language": "pass",
                    "dependency_core": "not_run",
                    "dependency_apps": "pass",
                    "shellcheck": "not_run",
                },
                "coverage": {
                    kind: {"covered": 0, "total": 0, "skipped": 0, "status": "not_run"}
                    for kind in ("field", "function", "class")
                },
                "inventory": [], "classes": [],
            },
        )
        self.assertEqual(result.stderr, "")

    def test_naming_checker_reports_findings_and_execution_errors(self):
        checker = "dev/naming/check_names.py"
        self.write("dev/naming/enforcement.json", '{"mode": "enforce"}')
        self.write("apps/example.py", "# Example\n")
        self.write(
            checker,
            """
            import argparse
            import json
            import sys
            from pathlib import Path

            assert sys.flags.isolated
            parser = argparse.ArgumentParser()
            parser.add_argument("--root", type=Path, required=True)
            parser.add_argument("--json", action="store_true", required=True)
            parser.add_argument("--include-source-text", action="store_true", required=True)
            args = parser.parse_args()
            assert (args.root / "apps/example.py").is_file()
            print(json.dumps([{
                "path": "apps/example.py", "line": 1,
                "rule": "module-name", "message": "Invalid module name."
            }]))
            raise SystemExit(1)
            """,
        )
        findings = self.scan("naming.module-name")
        self.assertEqual(findings[0]["path"], "apps/example.py")
        self.write(checker, "raise SystemExit(2)")
        self.scan("naming")

    def test_path_code_locates_tracked_entry_without_printing_name(self):
        name = "".join(map(chr, (99, 114, 111, 110, 104, 114)))
        path = self.repository / (name + ".txt")
        path.write_text("Sample")
        subprocess.run(["git", "add", "--", path], cwd=self.repository, check=True)
        from forbidden_name import redact_path

        code = redact_path(path.name).split()[-1].removesuffix("]")
        result = subprocess.run(
            [sys.executable, "-B", GATE, "--root", self.root, "--path-code", code],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"index": 1, "repository": "."})
        self.assertNotIn(name, result.stdout)

    def test_unicode_and_commit_messages(self):
        from forbidden_name import match_lines

        spelling = "".join(map(chr, (99, 114, 111, 110, 104, 114)))
        for variation in (
            "".join(chr(ord(char) + 0xFEE0) for char in spelling),
            spelling.replace("c", "ć"),
            spelling.replace("c", chr(0x441)),
            spelling.replace("o", chr(0x3BF)),
        ):
            with self.subTest(variation=variation):
                self.assertEqual(list(match_lines([variation])), [1])
        from unittest.mock import patch

        from forbidden_name import commit_findings

        with patch(
            "forbidden_name.git_output",
            side_effect=[b"revision", b"a" * 40 + b"\0" + spelling.encode() + b"\0"],
        ):
            self.assertEqual(
                list(commit_findings(self.repository, None)),
                [("git:aaaaaaaaaaaa", 1, "Forbidden product name in a commit message.")],
            )
        result = subprocess.run(
            [sys.executable, "-B", GATE, "--root", self.root, "--json"],
            capture_output=True,
            text=True,
            env=dict(os.environ, GIT_DIR=str(self.repository / "absent")),
        )
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_tracks_initialized_submodule_content(self):
        from unittest.mock import patch

        from forbidden_name import tracked_files

        name = "".join(map(chr, (99, 114, 111, 110, 104, 114)))
        child = self.repository / "sample-addon"
        child.mkdir()
        (child / ".git").write_text("gitdir: ../.git/modules/sample-addon")
        (child / "guide.txt").write_text(name)
        with patch(
            "forbidden_name.stage_entries", side_effect=[[("sample-addon", True)], [("guide.txt", False)]]
        ):
            self.assertEqual(
                list(tracked_files(self.repository)),
                [("sample-addon/guide.txt", 1, "Forbidden product name in tracked content.")],
            )

    def test_symlinks_excluded_directories_and_nul(self):
        self.write(f"{APP}/.hidden/broken.py", "!")
        self.write(f"{APP}/node_modules/broken.py", "!")
        self.scan()
        (self.root / f"{APP}/linked.py").symlink_to("missing.py")
        self.write(f"{APP}/broken.py", chr(0))
        self.scan("input", "input")

    def test_supported_python_version(self):
        from unittest.mock import patch

        from gate import supports_python

        with patch("sys.version_info", (3, 13)):
            self.assertFalse(supports_python())
        with patch("sys.version_info", (3, 14)):
            self.assertTrue(supports_python())

    def test_readiness_command_exposes_self_test(self):
        self.assertIn("--self-test", COMMAND.read_text())
        self.assertIn("unittest discover", COMMAND.read_text())

    def test_only_documented_layout_fields_are_exempt(self):
        self.write(
            DOCTYPE,
            json.dumps(
                {
                    "doctype": "DocType",
                    "description": "A record.",
                    "fields": [{"fieldtype": "HTML", "fieldname": "banner"}],
                }
            ),
        )
        self.scan("doctype")

    def test_yaml_accepts_indentless_sequence(self):
        self.write_contract()
        path = self.root / CONTRACT
        path.write_text("tags:\n- name: Cards\n" + path.read_text())
        self.write(f"{APP}/api.py", "import frappe\n@frappe.whitelist()\ndef run(): pass\n")
        self.scan()

    def test_naming_enforce_requires_checker(self):
        self.write("dev/naming/enforcement.json", '{"mode": "enforce"}')
        self.scan("naming-config")


if __name__ == "__main__":
    unittest.main()
