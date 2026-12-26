# SPDX-License-Identifier: MIT
"""Load the bench-free tr_localization unit tests into the dev/tests suite (G-65)."""

import importlib.util
import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parents[2] / "apps" / "tr_localization" / "tests"
BENCH_FREE_MODULES = (
    "test_cc_p250",
    "test_exchange_import",
    "test_install_permissions",
    "test_localization",
    "test_registration",
)


def load_tests(loader, standard_tests, pattern):
    suite = unittest.TestSuite()
    # These files import their neighbour by plain name.
    if str(TESTS_DIR) not in sys.path:
        sys.path.insert(0, str(TESTS_DIR))
    for name in BENCH_FREE_MODULES:
        path = TESTS_DIR / f"{name}.py"
        spec = importlib.util.spec_from_file_location(f"tr_localization_bench_free.{name}", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        suite.addTests(loader.loadTestsFromModule(module))
    return suite
