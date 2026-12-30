# SPDX-License-Identifier: MIT
"""Run the LIMIT-CC line-limit suite during `dev/bin/ai-readiness --self-test`."""

import importlib.util
import unittest
from pathlib import Path

SUITE_PATH = (
    Path(__file__).resolve().parents[2]
    / "apps/platform_core/platform_core/tests/test_limit_cc.py"
)


def _load_suite_module():
    spec = importlib.util.spec_from_file_location("limit_cc_suite", SUITE_PATH)
    suite_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suite_module)
    return suite_module


_SUITE = _load_suite_module()
LimitExamples = _SUITE.LimitExamples
LimitRules = _SUITE.LimitRules

if __name__ == "__main__":
    unittest.main()
