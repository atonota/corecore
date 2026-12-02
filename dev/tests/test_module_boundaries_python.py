"""dev/bin/module-boundaries runs on Python 3.14 and stops clearly on an older Python (AJA-6069)."""

import importlib.util
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

DEV = Path(__file__).resolve().parents[1]
SCRIPT = DEV / "bin/module-boundaries"
SPEC = importlib.util.spec_from_file_location("check_boundaries", DEV / "check_boundaries.py")
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)

FAKE_PYTHON = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_PYTHON_LOG"
"""


def environment(**extra):
    env = {key: env_entry for key, env_entry in os.environ.items() if not key.startswith("GIT_")}
    env.pop("MODULE_BOUNDARIES_PYTHON", None)
    env.update(extra)
    return env


def older_python():
    """Return a Python older than 3.14 from this machine, or None."""
    for name in ("python3.13", "python3.12", "python3.11", "python3.10", "python3.9", "/usr/bin/python3"):
        path = shutil.which(name)
        if not path:
            continue
        run = subprocess.run(
            [path, "-c", "import sys; print(sys.version_info < (3, 14))"],
            capture_output=True, text=True, check=False,
        )
        if run.stdout.strip() == "True":
            return path
    return None


class PythonVersionTests(unittest.TestCase):
    def test_python_314_is_accepted(self):
        CHECKER.require_python((3, 14, 0))
        CHECKER.require_python((3, 15, 1))

    def test_an_older_python_stops_with_a_clear_message_and_nonzero_code(self):
        with self.assertRaises(SystemExit) as raised:
            CHECKER.require_python((3, 13, 9))
        self.assertNotIn(raised.exception.code, (0, None))

    def test_wrapper_runs_python_314_by_default(self):
        with tempfile.TemporaryDirectory() as scratch_dir:
            fake_bin = Path(scratch_dir) / "bin"
            fake_bin.mkdir()
            fake = fake_bin / "python3.14"
            fake.write_text(FAKE_PYTHON, encoding="utf-8")
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            log = Path(scratch_dir) / "calls.log"
            run = subprocess.run(
                [str(SCRIPT)],
                env=environment(PATH=f"{fake_bin}{os.pathsep}{os.environ['PATH']}", FAKE_PYTHON_LOG=str(log)),
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            expected = ["-B", str(DEV / "check_boundaries.py")]
            self.assertEqual(log.read_text(encoding="utf-8").split(), expected)

    def test_wrapper_without_the_interpreter_names_python_314(self):
        run = subprocess.run(
            [str(SCRIPT)],
            env=environment(MODULE_BOUNDARIES_PYTHON="python-missing-aja6069"),
            capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("Python 3.14", run.stderr)

    def test_wrapper_on_an_older_python_fails_with_a_clear_message(self):
        python = older_python()
        if python is None:
            self.skipTest("No Python older than 3.14 on this machine")
        run = subprocess.run(
            [str(SCRIPT)],
            env=environment(MODULE_BOUNDARIES_PYTHON=python),
            capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("Python 3.14", run.stderr)
        self.assertNotIn("violation", run.stdout)


if __name__ == "__main__":
    unittest.main()
