# SPDX-License-Identifier: MIT
"""dev/bin/rule-gates runs every rule gate with one command (AJA-1342).

The tests copy the script into a temporary tree. Every gate there is a fake that records its
name and exits with a chosen code. So the tests check the order, the summary and the exit code
without running the real gates.

Run without Frappe:

    python3.14 -B -m unittest dev/tests/test_rule_gates.py
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "dev" / "bin" / "rule-gates"
GATES = (
    "module-boundaries",
    "naming",
    "ruff",
    "permission-reasons",
    "file-size",
    "baseline-shrink",
    "security-audit",
)
# Each fake records "<gate> <arguments>" and exits with the code in FAIL_<GATE>, default 0.
FAKE_SHELL = """#!/bin/bash
echo "{gate} $*" >> "$RULE_GATES_LOG"
code_name="FAIL_{variable}"
exit "${{!code_name:-0}}"
"""
FAKE_PYTHON = """import os, sys
with open(os.environ["RULE_GATES_LOG"], "a") as log:
    log.write("{gate} " + " ".join(sys.orig_argv[1:]) + "\\n")
sys.exit(int(os.environ.get("FAIL_{variable}", "0")))
"""
FAKES = {
    "dev/bin/module-boundaries": ("module-boundaries", FAKE_SHELL),
    "dev/naming/check_new_names.py": ("naming", FAKE_PYTHON),
    "dev/bin/ruff": ("ruff", FAKE_SHELL),
    "dev/tests/test_ignore_permissions_gate.py": ("permission-reasons", FAKE_PYTHON),
    "dev/gates/file_size.py": ("file-size", FAKE_PYTHON),
    "dev/gates/baseline_shrink.py": ("baseline-shrink", FAKE_PYTHON),
    "dev/bin/security-audit": ("security-audit", FAKE_SHELL),
}


# The tests must not read the developer's Git settings.
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(root: Path, *arguments: str) -> None:
    subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, check=True, env=GIT_ENV)


def variable(gate: str) -> str:
    return gate.upper().replace("-", "_")


class GateTree(unittest.TestCase):
    """A temporary tree with a copy of the script and a fake for every gate."""

    def setUp(self):
        if not SCRIPT.is_file():
            self.fail(f"{SCRIPT.relative_to(ROOT)} does not exist")
        self.tree = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tree)
        target = self.tree / "dev" / "bin" / "rule-gates"
        target.parent.mkdir(parents=True)
        shutil.copy2(SCRIPT, target)
        self.script = target
        for path, (gate, template) in FAKES.items():
            fake = self.tree / path
            fake.parent.mkdir(parents=True, exist_ok=True)
            fake.write_text(template.format(gate=gate, variable=variable(gate)), encoding="utf-8")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        self.log = self.tree / "gates.log"
        # security-audit reads the base branch refs/heads/backend. Jenkins and CI create it.
        git(self.tree, "init", "-q", "-b", "work")
        identity = ("-c", "user.name=Gate Test", "-c", "user.email=gate@example.test")
        git(self.tree, *identity, "commit", "-q", "--allow-empty", "-m", "base")
        git(self.tree, "update-ref", "refs/heads/backend", "HEAD")

    def run_gates(self, *arguments: str, fail: dict[str, int] | None = None):
        env = {
            key: setting
            for key, setting in os.environ.items()
            if not key.startswith(("FAIL_", "RULE_GATES_"))
        }
        env["RULE_GATES_LOG"] = str(self.log)
        env["RULE_GATES_PYTHON"] = sys.executable
        for gate, code in (fail or {}).items():
            env[f"FAIL_{variable(gate)}"] = str(code)
        return subprocess.run(
            [str(self.script), *arguments],
            cwd=self.tree,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def ran(self) -> list[str]:
        if not self.log.exists():
            return []
        return [line.split(" ", 1)[0] for line in self.log.read_text(encoding="utf-8").splitlines()]

    def calls(self) -> dict[str, str]:
        found = {}
        for line in self.log.read_text(encoding="utf-8").splitlines():
            gate, _, rest = line.partition(" ")
            found[gate] = rest
        return found


class RuleGatesTest(GateTree):
    def test_the_script_is_executable(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))

    def test_list_prints_the_gates_in_order(self):
        run = self.run_gates("--list")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.split(), list(GATES))
        self.assertEqual(self.ran(), [])

    def test_all_gates_run_in_order_and_pass(self):
        run = self.run_gates()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(self.ran(), list(GATES))
        self.assertIn("All 7 rule gates passed.", run.stdout)

    def test_a_failed_gate_does_not_stop_the_others(self):
        run = self.run_gates(fail={"naming": 1, "file-size": 2})
        self.assertEqual(run.returncode, 1)
        self.assertEqual(self.ran(), list(GATES))
        summary = run.stdout.split("Failed rule gates", 1)[1]
        self.assertIn("naming (exit 1)", summary)
        self.assertIn("file-size (exit 2)", summary)
        self.assertNotIn("ruff", summary)

    def test_the_last_gate_failing_still_fails_the_run(self):
        run = self.run_gates(fail={"security-audit": 1})
        self.assertEqual(run.returncode, 1)
        self.assertIn("security-audit (exit 1)", run.stdout)

    def test_named_gates_run_alone(self):
        run = self.run_gates("file-size")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.ran(), ["file-size"])

    def test_named_gates_keep_the_fixed_order(self):
        run = self.run_gates("security-audit", "naming")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.ran(), ["naming", "security-audit"])

    def test_unknown_gate_stops_before_any_gate(self):
        run = self.run_gates("naming", "lint")
        self.assertEqual(run.returncode, 2)
        self.assertIn("Unknown rule gate: lint", run.stderr)
        self.assertEqual(self.ran(), [])

    def test_bad_base_ref_stops_before_any_gate(self):
        for ref in ("", "-x"):
            with self.subTest(ref=ref):
                run = self.run_gates("--base-ref", ref)
                self.assertEqual(run.returncode, 2)
                self.assertEqual(self.ran(), [])

    def test_base_ref_reaches_the_baseline_gates(self):
        run = self.run_gates("--base-ref", "refs/heads/backend")
        self.assertEqual(run.returncode, 0, run.stderr)
        calls = self.calls()
        self.assertEqual(calls["naming"], "-B dev/naming/check_new_names.py --base-ref refs/heads/backend")
        self.assertEqual(calls["file-size"], "-I dev/gates/file_size.py --base-ref refs/heads/backend")
        self.assertEqual(
            calls["baseline-shrink"], "-I dev/gates/baseline_shrink.py --base-ref refs/heads/backend"
        )

    def test_the_default_base_is_origin_main(self):
        self.run_gates("naming")
        self.assertEqual(self.calls()["naming"], "-B dev/naming/check_new_names.py --base-ref origin/main")

    def test_permission_reasons_runs_the_g4_test(self):
        run = self.run_gates("permission-reasons", fail={"permission-reasons": 1})
        self.assertEqual(run.returncode, 1)
        self.assertEqual(
            self.calls()["permission-reasons"], "-B -m unittest dev/tests/test_ignore_permissions_gate.py"
        )


class SecurityAuditBaseTest(GateTree):
    def setUp(self):
        super().setUp()
        git(self.tree, "update-ref", "-d", "refs/heads/backend")

    def test_missing_backend_branch_fails_security_audit_without_running_it(self):
        run = self.run_gates()
        self.assertEqual(run.returncode, 1)
        self.assertEqual(self.ran(), [gate for gate in GATES if gate != "security-audit"])
        self.assertIn("security-audit (exit 2)", run.stdout)
        self.assertIn("refs/heads/backend", run.stderr)
        self.assertIn("git update-ref refs/heads/backend origin/main", run.stderr)

    def test_missing_backend_branch_does_not_stop_other_gates(self):
        run = self.run_gates("naming")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.ran(), ["naming"])


class MergeGateListTest(unittest.TestCase):
    def test_committer_list_names_rule_gates(self):
        for name in ("AGENTS.md", "CLAUDE.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            section = text.split("\n## Birleştirme kapıları\n", 1)[1].split("\n## ", 1)[0]
            with self.subTest(file=name):
                self.assertIn("dev/bin/rule-gates", section)


if __name__ == "__main__":
    unittest.main()
