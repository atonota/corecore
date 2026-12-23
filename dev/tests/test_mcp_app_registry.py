# SPDX-License-Identifier: MIT
"""Check the MCP app allowlist without starting a Frappe site."""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

REGISTRY = Path(__file__).resolve().parents[2] / "apps/platform_core/platform_core/ai/registry.py"
INSTALLED_HOOK = "platform_core.ai_tools.declarations"
MISSING_HOOK = "uninstalled_app.ai_tools.declarations"


class McpAppRegistryTests(unittest.TestCase):
    def test_only_installed_app_declarations_are_loaded(self):
        declaration = {"name": "count_records"}
        frappe = SimpleNamespace(
            log_error=Mock(),
            get_hooks=Mock(return_value=[MISSING_HOOK, INSTALLED_HOOK]),
            get_installed_apps=Mock(return_value=["frappe", "platform_core"]),
            get_attr=Mock(return_value=lambda: [declaration]),
        )
        spec = importlib.util.spec_from_file_location("mcp_registry_under_test", REGISTRY)
        registry = importlib.util.module_from_spec(spec)
        dependencies = {
            spec.name: registry,
            "frappe": frappe,
            "frappe.mcp.tools": SimpleNamespace(CompactJsonSchema=dict, ToolArguments=object),
            "pydantic": SimpleNamespace(BaseModel=object),
            "platform_core.ai": SimpleNamespace(policy=Mock(), risk=Mock()),
        }
        with patch.dict(sys.modules, dependencies):
            spec.loader.exec_module(registry)

        tool = SimpleNamespace(name="count_records")
        with patch.object(registry, "build_app_tool", return_value=tool):
            tools = registry.app_tools(set())

        frappe.get_attr.assert_called_once_with(INSTALLED_HOOK)
        self.assertEqual(tools, [tool])
