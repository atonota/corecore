# SPDX-License-Identifier: MIT
"""Website user method checks of the gate.

GateTests in test_gate.py mixes this class in. The tests keep their test_gate IDs.
"""

import json

from test_gate_support import APP, CONTRACT


class WebsiteUserChecks:
    """Website user method checks of the gate. It needs the GateTests helpers."""

    def test_website_user_methods_require_real_same_app_whitelisted_functions(self):
        self.write(
            f"{APP}/api.py",
            "import frappe\n@frappe.whitelist()\ndef run(): pass\ndef private(): pass",
        )
        self.write_contract()
        allowed = [
            "sample_app.api.run",
            "frappe.auth.get_logged_user",
            "logout",
            "frappe.desk.search.search_link",
        ]
        self.write(f"{APP}/hooks.py", f"website_user_allowed_methods = {allowed!r}")
        self.scan()
        for method in (
            "sample_app.api.missing",
            "sample_app.api.private",
            "frappe.auth.login",
            "other_app.api.run",
        ):
            with self.subTest(method=method):
                self.write(f"{APP}/hooks.py", f"website_user_allowed_methods = [{method!r}]")
                (finding,) = self.scan("website-user")
                self.assertIn(method, finding["message"])

    def test_website_user_accepts_non_manager_role_alternative(self):
        self.write(f"{APP}/hooks.py", 'website_user_allowed_methods = ["sample_app.api.run"]')
        self.write(
            f"{APP}/api.py",
            'import frappe\n@frappe.whitelist()\ndef run(): frappe.only_for(["Customer", "System Manager"])',
        )
        self.write_contract()
        self.scan()

    def test_website_user_rejects_privileged_endpoints(self):
        methods = (
            ("platform_core.api.mobile", "v1_cleanup", "pass"),
            ("platform_core.api.mobile", "revoke_user_installations", "pass"),
            ("press_tr.api.identity", "ensure_team", "pass"),
            ("press_tr.api.identity", "remove_team_member", "pass"),
            ("sample_app.api", "manage", 'frappe.only_for("System Manager")'),
            ("sample_app.api", "manage", 'frappe.only_for(roles="System Manager")'),
        )
        for module, method, body in methods:
            with self.subTest(method=method):
                app = module.split(".")[0]
                package = f"apps/{app}/{app}"
                source_path = f"{package}/{module.partition('.')[2].replace('.', '/')}.py"
                self.write(source_path, f"import frappe\n@frappe.whitelist()\ndef {method}(): {body}")
                self.write(f"{package}/hooks.py", f"website_user_allowed_methods = ['{module}.{method}']")
                self.write_contract(function=method)
                contract = self.root / CONTRACT
                contract.write_text(
                    contract.read_text().replace(f"sample_app.api.{method}", f"{module}.{method}")
                )
                if app == "platform_core":
                    self.write(
                        "dev/module-boundaries.json",
                        '{"path_owners": {"platform_core.api.ai": "platform_core.ai"}}',
                    )
                    self.write(f"{package}/ai/__init__.py", "")
                try:
                    (finding,) = self.scan("website-user")
                    self.assertIn(f"{module}.{method}", finding["message"])
                finally:
                    for path in (contract, self.root / f"{package}/hooks.py", self.root / source_path):
                        path.unlink()

    def test_website_user_rejects_rebound_whitelisted_name(self):
        self.write(f"{APP}/hooks.py", 'website_user_allowed_methods = ["sample_app.api.run"]')
        self.write_contract()
        for rebind in ("run = None", "def run(): pass", "if enabled: run = None"):
            with self.subTest(rebind=rebind):
                self.write(
                    f"{APP}/api.py",
                    "import frappe\n@frappe.whitelist()\ndef run(): pass\n" + rebind,
                )
                rules = ("website-user", "endpoint") if rebind.startswith("def") else ("website-user",)
                findings = self.scan(*rules)
                finding = next(violation for violation in findings if violation["rule"] == "website-user")
                self.assertIn("sample_app.api.run", finding["message"])

    def test_website_user_rejects_rebound_package_export(self):
        self.write(f"{APP}/hooks.py", 'website_user_allowed_methods = ["sample_app.run"]')
        self.write(f"{APP}/api.py", "import frappe\n@frappe.whitelist()\ndef run(): pass")
        self.write_contract()
        self.write(f"{APP}/__init__.py", "from .api import run\nrun = None")
        finding = self.finding(self.scan("website-user", "hook-dynamic"), "website-user")
        self.assertIn("sample_app.run", finding["message"])

    def test_website_user_rejects_dynamic_hook_construction(self):
        self.write(
            f"{APP}/hooks.py", 'website_user_allowed_methods = []\nwebsite_user_allowed_methods += ["logout"]'
        )
        (finding,) = self.scan("website-user")
        self.assertEqual(finding["line"], 2)

    def test_website_user_rejects_mutable_alias_for_list(self):
        self.write(
            f"{APP}/hooks.py",
            'METHODS = []\nwebsite_user_allowed_methods = METHODS\nMETHODS.append("frappe.auth.login")',
        )
        findings = {violation["rule"]: violation["line"] for violation in self.scan("website-user", "hook-dynamic")}
        self.assertEqual(findings, {"website-user": 2, "hook-dynamic": 3})

    def test_website_user_rejects_privileged_override_of_core_method(self):
        self.write(
            f"{APP}/hooks.py",
            """
            website_user_allowed_methods = ["frappe.desk.search.search_link"]
            override_whitelisted_methods = {"frappe.desk.search.search_link": "sample_app.api.run"}
            """,
        )
        self.write(
            f"{APP}/api.py",
            'import frappe\n@frappe.whitelist()\ndef run(): frappe.only_for("System Manager")',
        )
        self.write_contract()
        contract = self.root / CONTRACT
        contract.write_text(
            contract.read_text().replace(
                "responses:",
                "x-frappe-original: frappe.desk.search.search_link\n      responses:",
            )
        )
        (finding,) = self.scan("website-user")
        self.assertIn("sample_app.api.run", finding["message"])

    def test_website_user_checks_all_override_candidates(self):
        self.write(
            f"{APP}/hooks.py",
            """
            website_user_allowed_methods = ["frappe.desk.search.search_link"]
            override_whitelisted_methods = {
                "frappe.desk.search.search_link": ["sample_app.api.manage", "sample_app.api.run"],
            }
            """,
        )
        self.write(
            f"{APP}/api.py",
            """
            import frappe

            @frappe.whitelist()
            def manage():
                frappe.only_for("System Manager")

            @frappe.whitelist()
            def run():
                pass
            """,
        )
        self.write(
            CONTRACT,
            json.dumps(
                {
                    "paths": {
                        "/api/method/sample_app.api.manage": {
                            "post": {"summary": "Manage", "description": "Manage."}
                        },
                        "/api/method/sample_app.api.run": {
                            "post": {
                                "summary": "Read",
                                "description": "Read.",
                                "x-frappe-original": "frappe.desk.search.search_link",
                            }
                        },
                    }
                }
            ),
        )
        (finding,) = self.scan("website-user")
        self.assertIn("sample_app.api.manage", finding["message"])

    def test_website_user_rejects_constant_and_helper_role_guards(self):
        self.write(f"{APP}/hooks.py", 'website_user_allowed_methods = ["sample_app.api.run"]')
        self.write_contract()
        for guard, body in (
            ('ROLES = ["System Manager"]', "frappe.only_for(ROLES)"),
            ('def _guard(): frappe.only_for("System Manager")', "_guard()"),
        ):
            with self.subTest(body=body):
                self.write(f"{APP}/api.py", f"import frappe\n{guard}\n@frappe.whitelist()\ndef run(): {body}")
                self.scan("website-user")
