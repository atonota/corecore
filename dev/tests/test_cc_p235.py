# SPDX-License-Identifier: MIT
"""CC-P235: every Python test folder runs in GitHub CI, or this file names the reason it does not.

A test folder is a folder named `tests` or ending in `_tests` that holds a `test_*.py` file.
A folder runs in CI when a workflow step calls `unittest discover -s <folder>` without a file
pattern or a name filter. A new test folder fails this test until a workflow runs it or
NOT_IN_GITHUB_CI below gives the reason.

The identity sync gate is also checked here: a broken identity sync test makes its step fail.
"""

import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

try:
    import yaml
except ModuleNotFoundError as error:  # The dev tests job installs PyYAML. A skip there is a failure.
    raise unittest.SkipTest("Install dev/requirements-contract-tests.txt for the CI workflow test") from error


ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
IDENTITY_SYNC_FOLDER = "identity/identity_sync/tests"

BENCH = "Frappe bench tests. Jenkins runs them (see the header of .github/workflows/ci.yml)."
# Folder -> why GitHub CI does not run every test in it. Each entry must be an existing test folder.
NOT_IN_GITHUB_CI = {
    "apps/platform_core/platform_core/access/tests": BENCH,
    "apps/platform_core/platform_core/ai/tests": BENCH + " dev-tests runs only test_cc_p248.py (CC-P248).",
    "apps/platform_core/platform_core/idempotency/tests": BENCH,
    "apps/platform_core/platform_core/identity/tests": BENCH,
    "apps/platform_core/platform_core/mobile/tests": BENCH,
    "apps/platform_core/platform_core/model_gateway/tests": BENCH,
    "apps/platform_core/platform_core/net/tests": BENCH,
    "apps/platform_core/platform_core/privacy/tests": BENCH,
    "apps/platform_core/platform_core/reseller/tests": BENCH,
    "apps/platform_core/platform_core/setup/tests": BENCH,
    "apps/platform_core/platform_core/shell/contract_tests": BENCH,
    "apps/platform_core/platform_core/tests": BENCH,
    "apps/suite_modules/suite_modules/tests": BENCH + " contract runs the two files that need no site.",
    "apps/tr_localization/tests": BENCH,
    "apps/tr_localization/tr_localization/tests": BENCH,
    "apps/press_tr/tests": "Press bench tests. The contract job runs only test_translation_contract.py.",
    "identity/keycloak/tests": "The keycloak-theme job runs three chosen files. The other files need a Keycloak image.",
    "dev/mobile_test_app/tests": "The contract job runs only test_contract_examples.py.",
    "contracts/tests": "Not in GitHub CI yet. Open work outside CC-P235.",
    "deploy/parity/tests": "Not in GitHub CI yet. Open work outside CC-P235.",
    "e2e/mcp_oauth/tests": "Not in GitHub CI yet. Open work outside CC-P235.",
    "identity/atonota_login/tests": "Not in GitHub CI yet. Open work outside CC-P235.",
    "libs/oidc_verify/tests": "Not in GitHub CI yet. Open work outside CC-P235.",
}

SKIPPED_FOLDERS = {".git", "node_modules", "__pycache__", "venv", "site-packages"}
DISCOVER = re.compile(r"-m unittest discover\s+(?P<args>[^'\"\n]*)")


def find_test_folders(root):
    """Return the test folders below root as relative POSIX paths. A test folder hides its subfolders."""
    found = set()
    for current, folders, files in os.walk(root):
        folders[:] = sorted(
            name for name in folders if name not in SKIPPED_FOLDERS and not name.startswith(".")
        )
        here = Path(current)
        if here == root or not (here.name == "tests" or here.name.endswith("_tests")):
            continue
        if any(path.name.startswith("test_") for path in here.rglob("test_*.py")):
            found.add(here.relative_to(root).as_posix())
            folders[:] = []
    return found


def full_discover_folders(run_text):
    """Return the folders that a run script discovers without a file pattern or a name filter."""
    folders = set()
    for line in run_text.splitlines():
        match = DISCOVER.search(line.rstrip("\\ "))
        if not match:
            continue
        words = shlex.split(match["args"])
        if any(word in ("-p", "--pattern", "-k") for word in words):
            continue
        for flag in ("-s", "--start-directory"):
            if flag in words and words.index(flag) + 1 < len(words):
                folders.add(words[words.index(flag) + 1].rstrip("/"))
    return folders


def workflow_steps():
    for path in sorted(WORKFLOWS.glob("*.yml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_id, job in workflow["jobs"].items():
            for step in job.get("steps", []):
                yield path.name, job_id, job, step


def folders_run_in_ci():
    folders = set()
    for _, _, _, step in workflow_steps():
        folders |= full_discover_folders(step.get("run", ""))
    return folders


class EveryTestFolderRunsInCiTests(unittest.TestCase):
    def test_every_test_folder_runs_in_ci_or_has_a_reason(self):
        missing = sorted(find_test_folders(ROOT) - folders_run_in_ci() - set(NOT_IN_GITHUB_CI))
        self.assertEqual(
            missing, [],
            "Run these test folders in .github/workflows or add the reason to NOT_IN_GITHUB_CI",
        )

    def test_every_reason_names_an_existing_folder_that_ci_does_not_run(self):
        folders = find_test_folders(ROOT)
        for folder, reason in NOT_IN_GITHUB_CI.items():
            with self.subTest(folder=folder):
                self.assertIn(folder, folders)
                self.assertNotIn(folder, folders_run_in_ci(), "Remove the old reason")
                self.assertTrue(reason.strip())

    def test_identity_sync_tests_run_in_ci(self):
        self.assertIn(IDENTITY_SYNC_FOLDER, folders_run_in_ci())
        self.assertNotIn(IDENTITY_SYNC_FOLDER, NOT_IN_GITHUB_CI)

    def test_a_new_test_folder_without_ci_fails_the_check(self):
        with tempfile.TemporaryDirectory() as temp_root:
            root = Path(temp_root)
            for folder in ("dev/tests", "tools/new_tool/tests/fixtures", "web/node_modules/x/tests"):
                (root / folder).mkdir(parents=True)
                (root / folder / "test_example.py").write_text("", encoding="utf-8")
            (root / "dev/tests/data_tests").mkdir()
            self.assertEqual(find_test_folders(root), {"dev/tests", "tools/new_tool/tests"})
        ci_text = "python3.14 -B -m unittest discover -s dev/tests\n"
        self.assertEqual(
            {"dev/tests", "tools/new_tool/tests"} - full_discover_folders(ci_text), {"tools/new_tool/tests"}
        )

    def test_a_file_pattern_or_a_name_filter_is_not_a_full_run(self):
        ci_text = textwrap.dedent("""\
            python3.14 -B -m unittest discover -s identity/keycloak/tests -p test_theme_image.py
            python3.14 -B -m unittest discover -s identity/keycloak/tests -k test_files
            python -I -m unittest discover -s dev/name_guard/tests -v
              "$5" -B -m unittest discover -s identity/identity_sync/tests -t identity/identity_sync -v
            ' sh "$(id -u)"
            """)
        self.assertEqual(
            full_discover_folders(ci_text), {"dev/name_guard/tests", "identity/identity_sync/tests"}
        )


FAKE_TOOLS = {
    # sudo, unshare and setpriv drop their options and run the rest. ip does nothing.
    "sudo": 'exec "$@"\n',
    "unshare": 'while [ "${1#-}" != "$1" ]; do shift; done\nexec "$@"\n',
    "setpriv": 'while [ "${1#-}" != "$1" ]; do shift; done\nexec "$@"\n',
    "ip": "exit 0\n",
}

PASSING_TEST = """\
import unittest
import identity_sync


class PassingTest(unittest.TestCase):
    def test_package_imports(self):
        self.assertTrue(identity_sync.__name__)
"""
BROKEN_TEST = """\
import unittest


class BrokenTest(unittest.TestCase):
    def test_broken(self):
        self.assertEqual(1, 2)
"""


class IdentitySyncGateTests(unittest.TestCase):
    def setUp(self):
        self.job = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["jobs"]["identity-sync"]
        self.step = next(step for step in self.job["steps"] if step.get("name") == "Identity sync tests")

    def test_gate_has_no_skip_path_and_blocks_the_aggregate(self):
        jobs = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["jobs"]
        self.assertIn("identity-sync", jobs["build-and-test"]["needs"])
        self.assertNotIn("if", self.job)
        self.assertFalse(self.job.get("continue-on-error"))
        for step in self.job["steps"]:
            self.assertNotIn("if", step)
            self.assertFalse(step.get("continue-on-error"))

    def test_gate_runs_without_outside_network_or_secrets(self):
        run = self.step["run"]
        self.assertIn("sudo unshare --net ", run)
        self.assertIn("ip link set lo up", run)
        self.assertIn("exec setpriv --reuid=", run)
        self.assertNotIn("secrets.", run)
        self.assertNotIn("env", self.step)
        self.assertNotIn("env", self.job)

    def run_step(self, test_text):
        """Run the CI step on a copy of the identity sync package with one test file."""
        with tempfile.TemporaryDirectory() as temp_root:
            base = Path(temp_root)
            repo = base / "repo"
            shutil.copytree(
                ROOT / "identity/identity_sync/identity_sync", repo / "identity/identity_sync/identity_sync",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            tests = repo / IDENTITY_SYNC_FOLDER
            tests.mkdir()
            (tests / "__init__.py").write_text("", encoding="utf-8")
            (tests / "test_gate.py").write_text(test_text, encoding="utf-8")
            fake_bin = base / "bin"
            fake_bin.mkdir()
            for name, body in FAKE_TOOLS.items():
                (fake_bin / name).write_text("#!/bin/sh\n" + body, encoding="utf-8")
                (fake_bin / name).chmod(0o755)
            (fake_bin / "python3.14").symlink_to(sys.executable)
            env = {key: setting for key, setting in os.environ.items() if not key.startswith(("GIT_", "PYTHON"))}
            env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
            return subprocess.run(
                ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", self.step["run"]],
                cwd=repo, env=env, capture_output=True, text=True, check=False, timeout=120,
            )

    def test_step_passes_when_the_identity_sync_tests_pass(self):
        step_run = self.run_step(PASSING_TEST)
        self.assertEqual(step_run.returncode, 0, step_run.stderr)
        self.assertIn("test_package_imports", step_run.stderr)

    def test_a_broken_identity_sync_test_fails_the_step(self):
        step_run = self.run_step(BROKEN_TEST)
        self.assertNotEqual(step_run.returncode, 0, step_run.stderr)
        self.assertIn("FAILED (failures=1)", step_run.stderr)


if __name__ == "__main__":
    unittest.main()
