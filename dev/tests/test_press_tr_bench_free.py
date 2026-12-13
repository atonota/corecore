# SPDX-License-Identifier: MIT
"""Load the bench-free press_tr unit tests into the dev/tests suite (G-49, G-18)."""

import importlib.util
import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parents[2] / "apps" / "press_tr" / "tests"
BENCH_FREE_MODULES = (
    "test_app_release",
    "test_backup_keys",
    "test_invoice_email",
    "test_module_boundaries",
    "test_outbound_delivery",
    "test_outbound_email_hooks",
    "test_press_patch_list",
    "test_site_config_keys",
    "test_support_consent",
    "test_support_service",
    "test_support_tenant_session",
)


def load_tests(loader, standard_tests, pattern):
    suite = unittest.TestSuite()
    # Some of these files import their neighbours by plain name.
    if str(TESTS_DIR) not in sys.path:
        sys.path.insert(0, str(TESTS_DIR))
    for name in BENCH_FREE_MODULES:
        path = TESTS_DIR / f"{name}.py"
        spec = importlib.util.spec_from_file_location(f"press_tr_bench_free.{name}", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        suite.addTests(loader.loadTestsFromModule(module))
    return suite
