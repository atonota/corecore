# SPDX-License-Identifier: MIT
"""Run the bench-free CC-P688 SDK ubiquitous language suite inside GitHub CI dev-tests."""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = ROOT / "apps/platform_core"
SUITE_PATH = APP_ROOT / "platform_core/tests/test_cc_p688.py"


def load_tests(loader: unittest.TestLoader, _tests, _pattern):
	if str(APP_ROOT) not in sys.path:
		sys.path.insert(0, str(APP_ROOT))
	spec = importlib.util.spec_from_file_location("cc_p688_sdk_suite", SUITE_PATH)
	suite_module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(suite_module)
	return loader.loadTestsFromModule(suite_module)


if __name__ == "__main__":
	unittest.main()
