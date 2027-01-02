# SPDX-License-Identifier: MIT
"""Whitelisted endpoint, override and test base checks of the gate.

GateTests in test_gate.py mixes this class in. The tests keep their test_gate IDs.
"""

import json

from test_gate_support import APP, CONTRACT


class EndpointChecks:
    """Whitelisted endpoint, override and test base checks of the gate. It needs the GateTests helpers."""

    def test_whitelisted_test_endpoint_is_reported_even_with_contract(self):
        cases = (
            ("identity/tests/mobile_stub.py", "identity.tests.mobile_stub"),
            ("test_mobile.py", "test_mobile"),
            ("test_support/__init__.py", "test_support"),
        )
        for relative, module in cases:
            with self.subTest(relative=relative):
                path = f"{APP}/{relative}"
                self.write(
                    path,
                    """
                    from frappe import whitelist as expose

                    @expose()
                    def whoami():
                        return {}
                    """,
                )
                self.write(
                    CONTRACT,
                    f"""
                    paths:
                      /api/method/sample_app.{module}.whoami:
                        post:
                          summary: Read identity
                          description: Read the request identity.
                    """,
                )
                try:
                    findings = self.scan("test-endpoint")
                    self.assertEqual((findings[0]["path"], findings[0]["line"]), (path, 4))
                finally:
                    (self.root / path).unlink()

    def test_whitelisted_wrapper_assigned_at_import_is_reported(self):
        self.write(
            f"{APP}/identity/tests/mobile_stub.py",
            """
            import frappe

            def whoami():
                return {}

            whoami = frappe.whitelist()(whoami)
            """,
        )
        findings = self.scan("endpoint", "test-endpoint")
        self.assertEqual({finding["line"] for finding in findings}, {6})

    def test_test_only_registration_does_not_expose_an_endpoint_on_import(self):
        self.write(
            f"{APP}/identity/tests/mobile_stub.py",
            """
            import frappe

            def whoami():
                return {}

            def register():
                if not frappe.in_test:
                    raise RuntimeError("Only available in tests.")
                return frappe.whitelist()(whoami)
            """,
        )
        self.scan()

    def test_nested_whitelist_and_external_overrides(self):
        self.write(
            f"{APP}/api.py",
            """
            import frappe
            def factory():
                @frappe.whitelist(allow_guest=True)
                def wrapper():
                    pass
                return wrapper
            run = factory()
            """,
        )
        self.scan("endpoint")
        self.write(
            f"{APP}/hooks.py", 'override_whitelisted_methods = {"frappe.example.run": "sample_app.api.run"}'
        )
        self.scan("endpoint", "endpoint")
        self.write_contract()
        contract = self.root / CONTRACT
        contract.write_text(
            contract.read_text().replace(
                "responses:", "x-frappe-original: frappe.example.run\n      responses:"
            )
        )
        self.scan()

    def test_hyphenated_public_method_override_needs_its_original(self):
        # Press posts to /api/method/create-fc-invoice. Frappe accepts that key in the hook (CC-P210).
        self.write(f"{APP}/api.py", "import frappe\n@frappe.whitelist()\ndef run():\n    pass\n")
        self.write(f"{APP}/hooks.py", 'override_whitelisted_methods = {"create-fc-invoice": "sample_app.api.run"}')
        self.write_contract()
        self.scan("endpoint")
        contract = self.root / CONTRACT
        contract.write_text(
            contract.read_text().replace("responses:", "x-frappe-original: [create-fc-invoice]\n      responses:")
        )
        self.scan()

    def test_imported_test_base_exempts_shared_subclasses(self):
        self.write(
            "dev/module-boundaries.json", json.dumps({"path_owners": {"sample_app.api.ai": "sample_app.ai"}})
        )
        self.write(
            f"{APP}/ai/tests/base.py",
            """
            from frappe.tests import IntegrationTestCase
            class CommonCase(IntegrationTestCase):
                pass
        """,
        )
        self.write(
            f"{APP}/ai/tests/test_x.py",
            """
            import frappe
            from .base import CommonCase as Base
            class Check(Base):
                def test_sql(self):
                    frappe.db.sql("SELECT 1")
                    model = "gpt-4o"
        """,
        )
        self.scan()

    def test_frappe_test_base_exports_exempt_test_class(self):
        for module, base in (
            ("frappe.tests.test_api", "FrappeAPITestCase"),
            ("frappe.tests.classes", "IntegrationTestCase"),
            ("frappe.tests.classes", "UnitTestCase"),
            ("frappe.tests.classes.unit_test_case", "UnitTestCase"),
            ("frappe.tests.classes.integration_test_case", "IntegrationTestCase"),
        ):
            with self.subTest(module=module, base=base):
                self.write(
                    f"{APP}/tests/test_api.py",
                    f"from {module} import {base} as Base\n"
                    "class Check(Base):\n    def test_model(self):\n"
                    "        model = 'gpt-4o'\n",
                )
                self.scan()

    def test_local_import_does_not_turn_non_test_base_into_test_case(self):
        self.write(
            "dev/module-boundaries.json", json.dumps({"path_owners": {"sample_app.api.ai": "sample_app.ai"}})
        )
        self.write(
            f"{APP}/ai/tests/base.py",
            """
            class Base:
                pass
            def local_test():
                from unittest import TestCase as Base
            class CommonCase(Base):
                pass
        """,
        )
        self.write(
            f"{APP}/ai/tests/test_x.py",
            """
            import frappe
            from .base import CommonCase
            class Check(CommonCase):
                def run(self):
                    frappe.db.sql("SELECT 1")
        """,
        )
        self.scan("sql")

    def test_override_requires_original_on_target_operation(self):
        self.write(f"{APP}/api.py", "import frappe\n@frappe.whitelist()\ndef run(): pass\n")
        self.write(
            f"{APP}/hooks.py",
            """
            override_whitelisted_methods = {
                "frappe.example.run": "sample_app.api.run",
                "hrms.example.run": "sample_app.api.run",
            }
        """,
        )
        self.write_contract()
        self.scan("endpoint", "endpoint")
        path = self.root / CONTRACT
        source = path.read_text()
        path.write_text(
            source
            + """
  /api/method/frappe.example.run:
    post:
      summary: Run the original route.
      description: Run a card.
"""
        )
        self.scan("endpoint", "endpoint")
        for extension in (
            'x-frappe-original: ["frappe.example.run", hrms.example.run]',
            "x-frappe-original:\n      - frappe.example.run\n      - hrms.example.run",
        ):
            with self.subTest(extension=extension):
                path.write_text(source.replace("responses:", extension + "\n      responses:"))
                self.scan()
        path.write_text(
            json.dumps(
                {
                    "paths": {
                        "/api/method/sample_app.api.run": {
                            "post": {
                                "summary": "Run.",
                                "description": "Run.",
                                "x-frappe-original": ["frappe.example.run", "hrms.example.run"],
                            }
                        }
                    }
                }
            )
        )
        self.scan()

    def test_runtime_whitelist_in_production(self):
        self.write(f"{APP}/hooks.py", 'before_request = ["sample_app.api.register"]')
        self.write(
            f"{APP}/api.py",
            """
            import frappe
            def read():
                pass
            def register():
                frappe.whitelist(allow_guest=True)(read)
        """,
        )
        self.scan("endpoint")

    def test_production_references_disable_test_exemption(self):
        self.write(
            "dev/module-boundaries.json", json.dumps({"path_owners": {"sample_app.api.ai": "sample_app.ai"}})
        )
        self.write(
            f"{APP}/ai/tests/test_helper.py",
            """
            from unittest import TestCase
            import frappe
            class Helper(TestCase):
                def test_run(self):
                    frappe.db.sql("SELECT 1")
            """,
        )
        self.scan()
        self.write(f"{APP}/ai/service.py", "from .tests.test_helper import Helper")
        self.scan("sql")
        (self.root / f"{APP}/ai/service.py").unlink()
        self.write(f"{APP}/hooks.py", 'after_install = "sample_app.ai.tests.test_helper.Helper.test_run"')
        self.scan("sql")

    def test_nested_whitelist_does_not_prove_unrelated_factory_result(self):
        self.write(
            f"{APP}/api.py",
            """
            import frappe
            def factory():
                @frappe.whitelist(allow_guest=True)
                def wrapper():
                    pass
                return object()
            run = factory()
            """,
        )
        self.write_contract()
        findings = self.scan("endpoint", "endpoint")
        self.assertTrue(any("Cannot resolve nested" in finding["message"] for finding in findings))
