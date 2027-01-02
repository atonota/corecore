# SPDX-License-Identifier: MIT
"""Load the bench-free press_tr unit tests into the dev/tests suite (G-49, G-18, G-10, G-9, G-17)."""

import importlib.util
import sys
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parents[2] / "apps" / "press_tr" / "tests"
BENCH_FREE_MODULES = (
    "test_account_deletion_white_label",
    "test_app_release",
    "test_backup_keys",
    "test_cc_13",
    "test_cc_05",
    "test_cc_31",
    "test_cc_38",
    "test_cc_45",
    "test_cc_p212",
    "test_cc_30",
    "test_cc_p224",
    "test_due_closure_erasure",
    "test_cc_p290",
    "test_cc_p357",
    "test_cc_47",
    "test_cc_p205",
    "test_cc_p223",
    "test_cc_p202",
    "test_cc_p206",
    "test_cc_p209",
    "test_cc_p203",
    "test_cc_p195",
    "test_cc_p352",
    "test_cc_p204",
    "test_cc_p328",
    "test_cc_p252",
    "test_cc_p316",
    "test_cc_p337",
    "test_cc_p343",
    "test_cc_p349",
    "test_cc_p350",
    "test_exchange_rates",
    "test_invoice_email",
    "test_iyzico_webhook",
    "test_module_boundaries",
    "test_operator_reads",
    "test_outbound_configuration",
    "test_outbound_delivery",
    "test_outbound_email_hooks",
    "test_plans",
    "test_press_core_guard",
    "test_press_patch_list",
    "test_service_announcements",
    "test_site_config_keys",
    "test_status_pages",
    "test_cc_p232",
    "test_support_consent",
    "test_support_requests",
    "test_support_service",
    "test_support_tenant_session",
    "test_translation_contract",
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
