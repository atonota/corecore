# SPDX-License-Identifier: MIT
"""Run the LIMIT-CC line-limit suite during `dev/bin/ai-readiness --self-test`."""

import importlib.util
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SUITE_PATH = (
    Path(__file__).resolve().parents[2]
    / "apps/platform_core/platform_core/tests/test_limit_cc.py"
)


def _load_suite_module():
    spec = importlib.util.spec_from_file_location("limit_cc_suite", SUITE_PATH)
    suite_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suite_module)
    return suite_module


_SUITE = _load_suite_module()
LimitExamples = _SUITE.LimitExamples
LimitRules = _SUITE.LimitRules


class ReadinessCommandTests(unittest.TestCase):
    def test_default_root_checks_file_length_and_runs_gate(self):
        # Exercise the system Bash (3.2 on macOS) from outside the checked repository.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "sample repository"
            wrapper = root / "dev/bin/ai-readiness"
            checks = root / "dev/ai_readiness"
            wrapper.parent.mkdir(parents=True)
            checks.mkdir()
            shutil.copyfile(_SUITE.READINESS, wrapper)
            for script in ("file_length.py", "forbidden_name.py"):
                shutil.copyfile(Path(__file__).with_name(script), checks / script)
            (checks / "gate.py").write_text('print("gate ran")\n', encoding="utf-8")
            (root / "long.py").write_text("x = 1\n" * 1000, encoding="utf-8")
            subprocess.run(["git", "init", "--quiet"], cwd=root, check=True)
            subprocess.run(["git", "add", "long.py"], cwd=root, check=True)
            command_run = subprocess.run(
                ["/bin/bash", wrapper], cwd=folder, capture_output=True, text=True, check=False
            )
            self.assertIn("long.py:1000 [file-length]", command_run.stderr)
            self.assertEqual(command_run.stdout.strip(), "gate ran")
            self.assertEqual(command_run.returncode, 1)


if __name__ == "__main__":
    unittest.main()
