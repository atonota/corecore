# SPDX-License-Identifier: MIT
"""G-90: run masking golden and personal field tests in CI.

Each test module runs in a separate process because both install their own
fake frappe stand-in module in sys.modules and corrupt each other in one process.
"""

import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
ISOLATED_TESTS = (
    ("model_gateway/tests/test_masking_golden.py", 13),
    ("ai/tests/test_personal_fields.py", 10),
)


class TestAiMaskingGolden(unittest.TestCase):
    def test_masking_and_personal_field_suites(self):
        env = {**os.environ, "PYTHONPATH": str(APP)}
        for relative_path, expected_count in ISOLATED_TESTS:
            with self.subTest(path=relative_path):
                path = APP / "platform_core" / relative_path
                self.assertTrue(path.is_file(), f"Missing test file: {path}")
                completed = subprocess.run(
                    [sys.executable, "-B", "-m", "unittest", str(path)],
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr[-2000:])
                self.assertIn(f"Ran {expected_count} tests", completed.stderr)
