# SPDX-License-Identifier: MIT
"""Bench-free CI tests for G-90, G-18, G-35, G-127, G-92, CC-P355, CC-P364, CC-P365,
CC-P367, CC-P368, CC-P377, CC-P395, CC-P400 and CC-P429.

The files cover AI tools, privacy, model gateway, plan quota, support sessions and subscriptions.
CC-P355 adds the check of the machine translation drafts. CC-P429 adds their human review.
CC-P376 adds the router that takes a figure question to a report.
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
BENCH_FREE_TESTS = (
    "ai/test_writer_assistant_api.py",
    "ai/tests/test_cc_p376.py",
    "ai/tests/test_cc_p377.py",
    "ai/tests/test_cc_p395.py",
    "ai/tests/test_cc_p396.py",
    "ai/tests/test_cc_p397.py",
    "ai/tests/test_cc_p399.py",
    "ai/tests/test_cc_p400.py",
    "identity/tests/test_support_link.py",
    "identity/tests/test_support_session.py",
    "privacy/tests/test_masking.py",
    "model_gateway/tests/test_metadata.py",
    "model_gateway/tests/test_plan_quota.py",
    "model_gateway/tests/test_switch_schema.py",
    "model_gateway/tests/test_trace_storage.py",
    "test_subscription.py",
    "tests/test_cc_p355.py",
    "tests/test_cc_p363.py",
    "tests/test_cc_p364.py",
    "tests/test_cc_p365.py",
    "tests/test_cc_p366.py",
    "tests/test_cc_p367.py",
    "tests/test_cc_p368.py",
    "tests/test_cc_p369.py",
    "tests/test_cc_p402.py",
    "tests/test_cc_p410.py",
    "tests/test_cc_p429.py",
    "tests/test_cc_p504.py",
    "tests/test_public_01.py",
    "tests/test_public_06.py",
)

if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))


# Stand-in error types for a process without the agent database client. They are made once, so a
# second discovery in the same process raises the types that `trace_storage` already catches.
AgentDatabaseError = type("RedisError", (Exception,), {})
STAND_IN_ERRORS = {
    "RedisError": AgentDatabaseError,
    "ConnectionError": type("ConnectionError", (AgentDatabaseError,), {}),
    "ReadOnlyError": type("ReadOnlyError", (AgentDatabaseError,), {}),
}


def agent_database_client():
    """Return stand-in modules for the agent database client when the client is not installed.

    The trace storage tests replace the connection, so only the error types are needed.
    """
    if importlib.util.find_spec("redis") is not None:
        return {}

    errors = types.ModuleType("redis.exceptions")
    vars(errors).update(STAND_IN_ERRORS)
    client = types.ModuleType("redis")
    client.exceptions = errors
    return {"redis": client, "redis.exceptions": errors}


def load_tests(loader, standard_tests, pattern):
    suite = unittest.TestSuite()
    stand_ins = agent_database_client()
    for relative_path in BENCH_FREE_TESTS:
        module_path = APP / "platform_core" / relative_path
        if not module_path.is_file():
            raise FileNotFoundError(module_path)
        module_name = "ai_bench_free." + relative_path.removesuffix(".py").replace("/", ".")
        spec = importlib.util.spec_from_file_location(module_name, module_path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        sys.modules.update(stand_ins)
        try:
            spec.loader.exec_module(module)
        finally:
            for stand_in_name in stand_ins:
                del sys.modules[stand_in_name]
        suite.addTests(loader.loadTestsFromModule(module))
    return suite
