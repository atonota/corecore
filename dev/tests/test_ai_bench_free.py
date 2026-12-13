# SPDX-License-Identifier: MIT
"""G-90: run bench-free privacy and model gateway tests in CI."""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
BENCH_FREE_TESTS = (
    "privacy/tests/test_masking.py",
    "model_gateway/tests/test_metadata.py",
    "model_gateway/tests/test_switch_schema.py",
)

if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))


def load_tests(loader, standard_tests, pattern):
    suite = unittest.TestSuite()
    for relative_path in BENCH_FREE_TESTS:
        module_path = APP / "platform_core" / relative_path
        if not module_path.is_file():
            raise FileNotFoundError(module_path)
        module_name = "ai_bench_free." + relative_path.removesuffix(".py").replace("/", ".")
        spec = importlib.util.spec_from_file_location(module_name, module_path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        suite.addTests(loader.loadTestsFromModule(module))
    return suite
