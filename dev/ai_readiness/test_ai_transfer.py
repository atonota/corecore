"""Exercise G-90 privacy checks in the AI readiness CI job without a Frappe site."""

import subprocess
import sys
import unittest
from pathlib import Path


class AITransferTests(unittest.TestCase):
    def test_gateway_privacy(self):
        # Isolate the gateway tests' site stand-in from the readiness suite.
        app = Path(__file__).resolve().parents[2] / "apps" / "platform_core"
        suites = (
            ("platform_core.ai.tests.test_personal_fields.TestToolFieldMasking",),
            (
                "platform_core.model_gateway.tests.test_trace_storage",
                "platform_core.model_gateway.tests.test_masking_golden",
            ),
        )
        for suite in suites:
            with self.subTest(suite=suite):
                subprocess.run([sys.executable, "-B", "-m", "unittest", *suite], cwd=app, check=True)
