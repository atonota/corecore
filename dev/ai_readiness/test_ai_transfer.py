"""Exercise G-90 privacy checks in the AI readiness CI job without a Frappe site."""

import multiprocessing
import sys
import unittest
from pathlib import Path


def run_suite(names):
    app = Path(__file__).resolve().parents[2] / "apps" / "platform_core"
    sys.path.insert(0, str(app))
    tests = unittest.defaultTestLoader.loadTestsFromNames(names)
    if not unittest.TextTestRunner().run(tests).wasSuccessful():
        raise SystemExit(1)


class AITransferTests(unittest.TestCase):
    def test_gateway_privacy(self):
        # Isolate the gateway tests' site stand-in from the readiness suite.
        context = multiprocessing.get_context("spawn")
        suites = (
            ("platform_core.ai.tests.test_personal_fields.TestToolFieldMasking",),
            (
                "platform_core.model_gateway.tests.test_trace_storage",
                "platform_core.model_gateway.tests.test_masking_golden",
            ),
        )
        for suite in suites:
            with self.subTest(suite=suite):
                test_worker = context.Process(target=run_suite, args=(suite,))
                test_worker.start()
                test_worker.join()
                self.assertEqual(test_worker.exitcode, 0)
