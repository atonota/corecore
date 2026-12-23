# SPDX-License-Identifier: MIT
"""dev/bin/module-boundaries runs on Python 3.14 and stops clearly on an older Python (AJA-6069).

check_boundaries.py reads Python 3.14 syntax. Python 3.9 cannot parse some sources, so it reported
wrong violations instead of a clear error. Both the wrapper and the checker refuse older Pythons.
"""

import contextlib
import importlib.util
import io
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

DEV = Path(__file__).resolve().parents[1]
SCRIPT = DEV / "bin" / "module-boundaries"
CHECKER_PATH = DEV / "check_boundaries.py"
SPEC = importlib.util.spec_from_file_location("check_boundaries", CHECKER_PATH)
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)

# A fake interpreter. It answers the version probe with FAKE_PYTHON_VERSION and logs other calls.
FAKE_PYTHON = """#!/usr/bin/env bash
if [ "$1" = -c ]; then
	printf '%s\\n' "$FAKE_PYTHON_VERSION"
	exit 0
fi
printf '%s\\n' "$*" >> "$FAKE_PYTHON_LOG"
echo "Module boundaries: 0 violation(s)"
"""


def environment(**extra):
    env = {key: setting for key, setting in os.environ.items() if not key.startswith("GIT_")}
    env.pop("MODULE_BOUNDARIES_PYTHON", None)
    env.update(extra)
    return env


def older_python():
    """Return a real Python older than 3.14 from this machine, or None."""
    for name in ("python3.13", "python3.12", "python3.11", "python3.10", "python3.9", "/usr/bin/python3"):
        path = shutil.which(name)
        if not path:
            continue
        probe = subprocess.run(
            [path, "-c", "import sys; print(sys.version_info < (3, 14))"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.stdout.strip() == "True":
            return path
    return None


class ModuleBoundariesPythonTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.bin = Path(self.scratch.name) / "bin"
        self.bin.mkdir()
        self.log = Path(self.scratch.name) / "calls.log"

    def fake(self, name):
        path = self.bin / name
        path.write_text(FAKE_PYTHON, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    def run_script(self, **extra):
        return subprocess.run(
            [str(SCRIPT)],
            env=environment(FAKE_PYTHON_LOG=str(self.log), **extra),
            capture_output=True,
            text=True,
            check=False,
        )

    def calls(self):
        return self.log.read_text(encoding="utf-8").split() if self.log.exists() else []

    def test_checker_accepts_python_314_and_newer(self):
        CHECKER.require_python((3, 14, 0))
        CHECKER.require_python((3, 15, 1))

    def test_checker_rejects_older_python_with_nonzero_exit_and_message(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            CHECKER.require_python((3, 13, 9))
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("Python 3.14", stderr.getvalue())

    def test_python_314_runs_the_checker_by_default(self):
        self.fake("python3.14")
        run = self.run_script(PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", FAKE_PYTHON_VERSION="3.14")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.calls(), ["-B", str(CHECKER_PATH)])

    def test_an_old_python_stops_with_a_clear_error(self):
        python = self.fake("python3.9")
        run = self.run_script(MODULE_BOUNDARIES_PYTHON=str(python), FAKE_PYTHON_VERSION="3.9")
        self.assertEqual(run.returncode, 2)
        self.assertIn("Python 3.14", run.stderr)
        self.assertIn("3.9", run.stderr)
        self.assertEqual(self.calls(), [], "the checker must not run on Python 3.9")

    def test_missing_interpreter_names_python_314(self):
        run = self.run_script(MODULE_BOUNDARIES_PYTHON=str(self.bin / "python-missing"))
        self.assertEqual(run.returncode, 2)
        self.assertIn("Python 3.14", run.stderr)

    def test_an_interpreter_that_fails_the_probe_stops_clearly(self):
        run = self.run_script(MODULE_BOUNDARIES_PYTHON=shutil.which("false"))
        self.assertEqual(run.returncode, 2)
        self.assertIn("Python 3.14", run.stderr)

    def test_a_real_older_python_does_not_pass_silently(self):
        python = older_python()
        if python is None:
            self.skipTest("No Python older than 3.14 on this machine")
        run = self.run_script(MODULE_BOUNDARIES_PYTHON=python)
        self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
        self.assertIn("Python 3.14", run.stderr)
        self.assertNotIn("violation", run.stdout)

    def test_the_checker_itself_refuses_an_older_python(self):
        python = older_python()
        if python is None:
            self.skipTest("No Python older than 3.14 on this machine")
        run = subprocess.run([python, "-B", str(CHECKER_PATH)], capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 2, run.stdout + run.stderr)
        self.assertIn("Python 3.14", run.stderr)


if __name__ == "__main__":
    unittest.main()
