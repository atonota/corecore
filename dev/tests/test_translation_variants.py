# SPDX-License-Identifier: MIT
"""CC-P302: every language variant file of the repository keeps only its differences.

GitHub CI runs this folder. The platform_core tests run only on a Frappe bench, so this file
runs the same check without Frappe. The check and its samples are in
apps/platform_core/platform_core/translation_variants.py and its test_cc_p302.py.
"""

import contextlib
import importlib.util
import io
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / "apps/platform_core/platform_core/translation_variants.py"


def _load_check():
    spec = importlib.util.spec_from_file_location("cc_p302_translation_variants", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TranslationVariantFilesTest(unittest.TestCase):
    def test_repository_variant_files_have_no_redundant_rows(self):
        check = _load_check()
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            exit_code = check.main([])

        self.assertEqual(exit_code, 0, output.getvalue())
        self.assertIn("platform_core", {app.name for app in check.repository_apps(ROOT)})


if __name__ == "__main__":
    unittest.main()
