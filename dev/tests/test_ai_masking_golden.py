# SPDX-License-Identifier: MIT
"""G-90: run the bench-free masking golden tests in CI, each file with its own modules.

Each file installs its own stand-in `frappe` module at import time. The loader gives every
file a clean module table and restores the table when the file has run.
"""

import importlib.util
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
# Path below `platform_core`, and the number of tests the file must run.
GOLDEN_FILES = (
    ("model_gateway/tests/test_masking_golden.py", 13),
    ("ai/tests/test_personal_fields.py", 10),
)


def is_app_module(module_name):
    return module_name in ("frappe", "platform_core") or module_name.startswith(("frappe.", "platform_core."))


class MaskingGoldenTests(unittest.TestCase):
    def run_file(self, relative_path):
        module_path = APP / "platform_core" / relative_path
        self.assertTrue(module_path.is_file(), module_path)
        module_name = "ai_masking_golden." + relative_path.removesuffix(".py").replace("/", ".")
        with patch.dict(sys.modules), patch.object(sys, "path", [str(APP), *sys.path]):
            for loaded_name in [name for name in sys.modules if is_app_module(name)]:
                del sys.modules[loaded_name]
            spec = importlib.util.spec_from_file_location(module_name, module_path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
            suite = unittest.defaultTestLoader.loadTestsFromModule(module)
            report = io.StringIO()
            outcome = unittest.TextTestRunner(stream=report, verbosity=0).run(suite)
        return outcome, report.getvalue()

    def test_each_file_passes_with_its_own_modules(self):
        for relative_path, expected_count in GOLDEN_FILES:
            with self.subTest(file=relative_path):
                outcome, report = self.run_file(relative_path)
                self.assertTrue(outcome.wasSuccessful(), report[-2000:])
                self.assertEqual(outcome.testsRun, expected_count)
