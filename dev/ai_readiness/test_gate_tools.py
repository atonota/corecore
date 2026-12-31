# SPDX-License-Identifier: MIT
"""AI tool, SQL, provider and model name checks of the gate.

GateTests in test_gate.py mixes this class in. The tests keep their test_gate IDs.
"""

import json

from test_gate_support import APP, READ_REGISTRATION


class ToolChecks:
    """AI tool, SQL, provider and model name checks of the gate. It needs the GateTests helpers."""

    def test_sql_in_ai_module_and_registered_tool(self):
        command = 'import frappe\n\ndef run():\n    return frappe.db.sql("SELECT 1")\n'
        self.write(f"{APP}/tools.py", command)
        self.write(
            f"{APP}/declarations.py",
            """
            def tools():
                "Register tools."
                return [{
                    "name": "read_card",
                    "description": "Read a card.",
                    "arguments": "sample_app.arguments.ReadCard",
                    "kind": "read",
                    "handler": "sample_app.tools.run",
                }]
            """,
        )
        self.scan()
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.declarations.tools"]\n')
        self.scan("sql")

    def test_specialist_tool_declaration_fields_pass_static_gate(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.declare"]')
        self.write(
            f"{APP}/tools.py",
            """
            def declare():
                "Register a specialist."
                return [{
                    "name": "clause_specialist",
                    "description": "Review contract clauses.",
                    "non_goals": ["Does not file taxes."],
                    "connection_type": "mcp",
                    "arguments": "sample_app.tools.Arguments",
                    "output_schema": "sample_app.tools.Output",
                    "kind": "read",
                    "roles": ["Accounts User"],
                    "max_risk_level": "R0",
                    "identity_propagation": "agent_token",
                    "license": "MIT",
                    "version": "1.0.0",
                    "data_destination": "https://specialist.example.test/mcp",
                    "timeout_seconds": 10,
                    "max_cost": "0.02",
                    "fallback_specialist": None,
                    "enabled": True,
                    "handler": "sample_app.tools.run",
                }]

            def run():
                return {"status": "ok"}
            """,
        )
        self.scan()

    def test_computed_tool_declarations(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.declare"]')
        self.write(
            f"{APP}/tools.py",
            """
            import frappe
            PATH = "sample_app.tools."
            BASE = {"description": "Write a card.", "kind": "write", "handler": PATH + "run"}

            def declare():
                "Register tools."
                return [{**BASE, "prepare": f"{PATH}prepare", "preview": f"{PATH}preview"}]

            def run():
                frappe.db.sql("SELECT 1")

            def prepare():
                frappe.db.sql("SELECT 1")

            def preview():
                pass
            """,
        )
        self.scan("sql", "sql")

    def test_unresolved_and_empty_tool_declarations(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.declare"]')
        for declaration in (
            '[{"description": "Read a card.", "kind": "read", "handler": build_path()}]',
            '[{"name": "read"}]',
            "[]",
        ):
            with self.subTest(result=declaration):
                self.write(f"{APP}/tools.py", f'def declare():\n    "Register tools."\n    return {declaration}\n')
                self.scan("ai-tool")

    def test_registered_tool_follows_same_app_helper_and_breaks_cycles(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.declare"]')
        self.write(
            f"{APP}/tools.py",
            """
            from . import service as helpers
            def declare():
                "Register tools."
                return [{"description": "Read a card.", "kind": "read", "handler": "sample_app.tools.run"}]
            def run():
                helpers.read()
        """,
        )
        self.write(
            f"{APP}/service.py",
            """
            import frappe
            from .tools import run
            def read():
                run()
                frappe.db.sql("SELECT 1")
        """,
        )
        self.scan("sql")

    def test_tool_sql_follows_nested_calls_and_function_references(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.declare"]')
        self.write(
            f"{APP}/queries.py",
            "import frappe\ndef read(): frappe.db.sql('SELECT 1')",
        )
        for body in (
            "    def inner():\n        from .queries import read\n        read()\n    inner()",
            "    from .queries import read\n    apply(read)",
        ):
            with self.subTest(body=body):
                self.write(
                    f"{APP}/tools.py",
                    READ_REGISTRATION + "def run():\n" + body,
                )
                (finding,) = self.scan("sql")
                self.assertEqual(finding["path"], f"{APP}/queries.py")

    def test_tool_sql_ignores_uncalled_and_other_app_functions(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.declarations.declare"]')
        self.write(
            f"{APP}/declarations.py",
            READ_REGISTRATION,
        )
        self.write(
            f"{APP}/tools.py",
            """
            import frappe
            from other_app.service import external
            def run():
                safe()
                external()
            def safe():
                pass
            def unused():
                frappe.db.sql("SELECT 1")
            """,
        )
        self.write(
            "apps/other_app/other_app/service.py",
            """
            import frappe
            def external():
                frappe.db.sql("SELECT 1")
            """,
        )
        self.scan()

    def test_registered_tool_follows_package_reexport(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.declare"]')
        self.write(f"{APP}/__init__.py", "from .tools import declare")
        self.write(
            f"{APP}/tools.py",
            """
            import frappe
            def declare():
                "Register tools."
                return [{"description": "Read a card.", "kind": "read", "handler": "sample_app.tools.run"}]
            def run():
                frappe.db.sql("SELECT 1")
            """,
        )
        finding = self.finding(self.scan("sql", "hook-dynamic"), "sql")
        self.assertEqual(finding["path"], f"{APP}/tools.py")

    def test_tool_helper_follows_chained_package_reexports(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.declarations.declare"]')
        self.write(
            f"{APP}/declarations.py",
            READ_REGISTRATION,
        )
        self.write(f"{APP}/__init__.py", "from .helpers import read")
        self.write(f"{APP}/helpers/__init__.py", "from .queries import query as read")
        self.write(f"{APP}/tools.py", "from . import read\ndef run(): read()")
        self.write(
            f"{APP}/helpers/queries.py",
            """
            import frappe
            def query():
                frappe.db.sql("SELECT 1")
            """,
        )
        finding = self.finding(self.scan("sql", "hook-dynamic"), "sql")
        self.assertEqual(finding["path"], f"{APP}/helpers/queries.py")

    def test_tool_helper_resolution_ignores_unrelated_local_alias(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.declare"]')
        self.write(
            f"{APP}/tools.py",
            """
            from .service import raw as read
            def declare():
                "Register tools."
                return [{"description": "Read a card.", "kind": "read", "handler": "sample_app.tools.run"}]
            def run():
                read()
            def unrelated():
                from .service import safe as read
                read()
        """,
        )
        self.write(
            f"{APP}/service.py",
            """
            import frappe
            def raw():
                frappe.db.sql("SELECT 1")
            def safe():
                pass
        """,
        )
        self.scan("sql")

    def test_sql_method_references(self):
        self.write(
            "dev/module-boundaries.json", json.dumps({"path_owners": {"sample_app.api.ai": "sample_app.ai"}})
        )
        self.write(
            f"{APP}/ai.py",
            """
            import frappe
            run = frappe.db.sql
            map(frappe.db.sql, queries)
        """,
        )
        self.scan("sql", "sql")

    def test_frappe_provider_imports(self):
        self.write(
            f"{APP}/api.py",
            """
            import frappe
            frappe.get_attr("transformers.pipeline")
            frappe.get_module("vertexai")
            frappe.get_module("genai")
        """,
        )
        self.scan("provider", "provider", "provider")

    def test_sql_public_paths_and_database_aliases(self):
        self.write(
            "dev/module-boundaries.json", json.dumps({"path_owners": {"sample_app.api.ai": "sample_app.ai"}})
        )
        self.write(f"{APP}/ai/__init__.py", "")
        self.write(
            f"{APP}/api/ai.py",
            """
            import frappe
            db = frappe.db
            frappe.local.db.sql("SELECT 1")
            db.sql_list("SELECT 1")
            db.multisql({})
            frappe.db.sql_ddl("SELECT 1")
            getattr(frappe.db, "sql")("SELECT 1")
            """,
        )
        self.scan(*(["sql"] * 5))

    def test_boundary_owner_requires_python_source(self):
        self.write(
            "dev/module-boundaries.json",
            json.dumps({"path_owners": {"sample_app.api.ai": "sample_app.absent"}}),
        )
        self.scan("input")

    def test_provider_families_and_dynamic_imports(self):
        self.write(
            "dev/module-boundaries.json",
            json.dumps({"path_owners": {}, "forbidden_imports": ["example_provider"]}),
        )
        self.write(
            f"{APP}/api.py",
            """
            from langchain_openai import Chat
            from llama_index.core import Index
            import example_provider_plugin
            from importlib import import_module as load
            load("openai")
            load(name="anthropic")
            """,
        )
        self.scan(*(["provider"] * 5))

    def test_model_names_in_assets_and_comments(self):
        self.write(f"{APP}/fixtures/examples.json", '{"model": "llama3.1:8b"}')
        self.write(f"{APP}/public/examples.js", 'export const model = "qwen2.5:7b";')
        self.write(f"{APP}/api.py", "# mistral-large-latest gemini-flash-latest command-r-plus")
        self.scan("model", "model", "model")

    def test_model_scan_checks_decoded_python_strings(self):
        self.write(f"{APP}/api.py", 'ESCAPED = "\\x67pt-4o"\nJOINED = "gpt" "-4o"')
        self.scan("model", "model")

    def test_tool_declaration_rejects_unknown_mapping_key(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.declare"]')
        self.write(
            f"{APP}/tools.py",
            """
            def declare():
                "Register tools."
                return [{"handler": "sample_app.tools.run", role(): "sample_app.tools.prepare"}]
            def run():
                pass
            def prepare():
                pass
            """,
        )
        self.scan("ai-tool")

    def test_tool_declaration_rejects_conditional_path(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.declare"]')
        self.write(
            f"{APP}/tools.py",
            """
            def declare():
                "Register tools."
                PATH = "sample_app.tools.first"
                if enabled():
                    PATH = "sample_app.tools.second"
                return [{"description": "Read a card.", "kind": "read", "handler": PATH}]
            def first():
                pass
            def second():
                pass
            """,
        )
        self.scan("ai-tool")

    def test_model_scan_preserves_numeric_suffix_names(self):
        self.write(f"{APP}/api.py", 'MODEL = "gpt-oss-20b"\nOTHER = "deepseek-r1"')
        self.scan("model", "model")

    def test_model_scan_accepts_review_item_label(self):
        self.write(f"{APP}/api.py", "# See O3 in the security review.")
        self.scan()
        self.write(f"{APP}/api.py", 'MODEL = "o3"')
        self.scan("model")

    def test_tool_registry_reports_missing_entry_and_description(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.missing", "sample_app.tools.declare"]')
        self.write(
            f"{APP}/tools.py",
            """
            def declare():
                return [{"kind": "read", "handler": "sample_app.tools.read"}]
            def read():
                pass
            """,
        )
        findings = self.scan("ai-tool", "ai-tool", "ai-tool")
        self.assertTrue(any("missing" in row["message"] for row in findings))
        self.assertTrue(any("docstring" in row["message"] for row in findings))
        self.assertTrue(any("description" in row["message"] for row in findings))

    def test_write_tool_requires_distinct_preview_and_shared_approval(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.declare"]')
        for fields, expected in (
            ({}, ("ai-tool",)),
            ({"preview": "sample_app.tools.write"}, ("ai-tool",)),
            ({"preview": "sample_app.tools.missing"}, ("ai-tool",)),
            ({"preview": "sample_app.tools.show", "requires_approval": False}, ("ai-tool",)),
            ({"preview": "sample_app.tools.show"}, ()),
        ):
            with self.subTest(fields=fields):
                entry = {
                    "description": "Write a card.",
                    "kind": "write",
                    "handler": "sample_app.tools.write",
                    **fields,
                }
                self.write(
                    f"{APP}/tools.py",
                    f'def declare():\n    "Register tools."\n    return [{entry!r}]\n'
                    "def write(): pass\ndef show(): pass",
                )
                self.scan(*expected)

    def test_write_tool_preview_cannot_call_execution_function(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.declare"]')
        self.write(
            f"{APP}/tools.py",
            """
            def declare():
                "Register tool."
                return [{
                    "description": "Write a card.", "kind": "write",
                    "handler": "sample_app.tools.run", "preview": "sample_app.tools.show",
                }]
            def run():
                pass
            def show():
                return run()
            """,
        )
        self.scan("ai-tool")

    def test_write_tool_preview_can_reuse_preparation(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.declare"]')
        self.write(
            f"{APP}/tools.py",
            """
            def declare():
                "Register tool."
                return [{
                    "description": "Write a card.", "kind": "write",
                    "handler": "sample_app.tools.run", "preview": "sample_app.tools.show",
                    "prepare": "sample_app.tools.prepare",
                }]
            def run():
                pass
            def prepare():
                return {"summary": "Plan a card update."}
            def show():
                return prepare()
            """,
        )
        self.scan()

    def test_write_tool_rejects_whitelisted_execution_function(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.api.declare"]')
        self.write(
            f"{APP}/api.py",
            """
            import frappe
            def declare():
                "Register tool."
                return [{
                    "description": "Write a card.", "kind": "write",
                    "handler": "sample_app.api.run", "preview": "sample_app.api.show",
                }]
            @frappe.whitelist()
            def run():
                pass
            def show():
                pass
            """,
        )
        self.write_contract()
        self.scan("ai-tool")

    def test_sql_in_helpers_referenced_from_nested_syntax(self):
        self.write(f"{APP}/hooks.py", 'ai_tools = ["sample_app.tools.declare"]')
        self.write(f"{APP}/queries.py", "import frappe\ndef read(): frappe.db.sql('SELECT 1')")
        for prefix, body in (
            ("def run():", "    task = lambda: read()"),
            ("def run():", "    class Reader:\n        def read(self): read()"),
            ("def run(value=read()):", "    pass"),
            ("@read()\ndef run():", "    pass"),
        ):
            with self.subTest(prefix=prefix, body=body):
                self.write(
                    f"{APP}/tools.py",
                    "from .queries import read\n" + READ_REGISTRATION + prefix + "\n" + body,
                )
                self.scan("sql")
