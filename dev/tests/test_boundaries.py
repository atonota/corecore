"""Contract examples from docs/isler/dev-ortam.md and D-11."""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

DEV = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_boundaries", DEV / "check_boundaries.py")
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)


class BoundaryTests(unittest.TestCase):
    def test_component_help_is_inside_the_shell_public_boundary(self):
        policy = json.loads((DEV / "module-boundaries.json").read_text())
        self.assertEqual(policy["path_owners"]["platform_core.api.help"], "platform_core.shell")
        self.assertIn(
            "platform_core.api.help.get_component_help", policy["public_paths"]["platform_core.shell"]
        )

    def test_app_modules_endpoint_only_reaches_the_allowed_ai_export(self):
        policy = json.loads((DEV / "module-boundaries.json").read_text())
        endpoint_source = (DEV.parent / "apps/platform_core/platform_core/api/app_modules.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("from platform_core.ai.registry import app_tool_references", endpoint_source)
        self.write("api/app_modules.py", endpoint_source)
        self.assertEqual(CHECKER.check(self.root, policy), [])

        for private_import in [
            "from platform_core.ai.store import user_enabled",
            "from ..ai.store import user_enabled",
            "from platform_core.ai.registry import all_tools",
            "import platform_core.ai.store",
            "from platform_core import ai",
            'import importlib\nimportlib.import_module("platform_core.ai.store")',
            'frappe.get_attr("platform_core.ai.store.user_enabled")',
            'import platform_core\nplatform_core.ai.store.user_enabled("demo")',
            "import platform_core\nsecret_ref = platform_core.ai.store",
        ]:
            with self.subTest(private_import=private_import):
                self.write("api/app_modules.py", f"{endpoint_source}\n{private_import}\n")
                violations = CHECKER.check(self.root, policy)
                self.assertTrue(
                    any("PUBLIC" in violation for violation in violations),
                    violations,
                )

        self.write("api/app_modules.py", endpoint_source)
        for caller in ("shell/api.py", "identity/api.py"):
            with self.subTest(caller=caller):
                self.write(caller, "from platform_core.ai.registry import app_tool_references\n")
                violations = CHECKER.check(self.root, policy)
                self.assertTrue(
                    any("IMPORT" in violation for violation in violations),
                    violations,
                )
                (self.root / "apps/platform_core/platform_core" / caller).unlink()

    def setUp(self):
        scratch = Path(os.environ.get("PANE_SCRATCH_DIR", DEV.parents[1] / ".pane/scratch"))
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.policy = {
            "modules": {
                "platform_core.identity": [],
                "platform_core.shell": [],
                "platform_core.ai": ["platform_core.identity", "platform_core.model_gateway"],
                "platform_core.model_gateway": [],
            },
            "public_paths": {
                "platform_core.identity": ["platform_core.identity", "platform_core.identity.api"],
                "platform_core.model_gateway": ["platform_core.model_gateway.api"],
            },
            "path_owners": {"platform_core.api.auth": "platform_core.identity"},
            "forbidden_imports": [
                "openai",
                "anthropic",
                "google.genai",
                "google.generativeai",
                "mistralai",
                "cohere",
                "ollama",
            ],
        }
        self.write(
            "identity/doctype/identity/identity.json", json.dumps({"name": "Identity", "module": "Identity"})
        )

    def write(self, name, text):
        path = self.root / "apps/platform_core/platform_core" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def errors(self):
        return CHECKER.check(self.root, self.policy)

    def test_tools_folder_is_outside_module_boundaries(self):
        # tools/press-ai is a standalone package, not a Frappe module.
        tool = self.root / "tools/press-ai/press_ai/client.py"
        tool.parent.mkdir(parents=True)
        tool.write_text("import openai\nfrom platform_core.identity.internal import secret\n")
        self.assertEqual(self.errors(), [])

    def test_rejects_import_and_relative_alias(self):
        for code in [
            "import platform_core.identity.api",
            "from ..identity.api import resolve",
            "from platform_core import identity",
            "from .. import identity",
        ]:
            with self.subTest(code=code):
                self.write("shell/api.py", code)
                self.assertTrue(any("IMPORT" in e for e in self.errors()))

    def test_ai_calls_public_function(self):
        self.write("ai/tools.py", "from platform_core.identity.api import resolve")
        self.assertEqual(self.errors(), [])

    def test_ai_calls_public_model_gateway_completion(self):
        self.write("ai/tools.py", "from platform_core.model_gateway.api import complete")
        self.assertEqual(self.errors(), [])
        self.assertTrue((DEV.parent / "apps/platform_core/platform_core/model_gateway/api.py").is_file())

    def test_ai_cannot_import_the_internal_model_gateway(self):
        self.write("ai/tools.py", "from platform_core.model_gateway.gateway import complete")
        self.assertTrue(any("PUBLIC" in error for error in self.errors()))

    def test_ai_cannot_call_private_function_or_internal_module(self):
        for code in [
            "from platform_core.identity.api import _resolve",
            "from platform_core.identity.api import *",
            "import platform_core.identity.internal",
        ]:
            with self.subTest(code=code):
                self.write("ai/tools.py", code)
                self.assertTrue(any("PUBLIC" in e for e in self.errors()))

    def test_gateway_cannot_call_other_modules(self):
        self.write("model_gateway/route.py", "from platform_core.identity.api import resolve")
        self.assertTrue(any("IMPORT" in e for e in self.errors()))

    def test_other_modules_cannot_call_ai_or_gateway(self):
        for target in ["ai", "model_gateway"]:
            with self.subTest(target=target):
                self.write("identity/api.py", f"import platform_core.{target}.api")
                self.assertTrue(any("IMPORT" in e for e in self.errors()))

    def test_cycles_are_reported(self):
        self.policy["modules"]["platform_core.identity"] = ["platform_core.shell"]
        self.policy["modules"]["platform_core.shell"] = ["platform_core.identity"]
        self.policy["public_paths"]["platform_core.shell"] = ["platform_core.shell.api"]
        self.write("identity/api.py", "import platform_core.shell.api")
        self.write("shell/api.py", "import platform_core.identity.api")
        self.assertTrue(any("CYCLE" in e for e in self.errors()))

    def test_provider_imports_are_rejected_everywhere(self):
        for code in [
            "import openai as sdk",
            "from google import genai",
            "from google.generativeai import GenerativeModel",
            "import anthropic",
            "import mistralai",
            "import cohere",
            "import ollama",
        ]:
            with self.subTest(code=code):
                self.write("model_gateway/route.py", code)
                self.assertTrue(any("PROVIDER" in e for e in self.errors()))

    def test_dynamic_literal_imports_are_checked(self):
        self.write(
            "shell/api.py",
            """from importlib import import_module as load
load("platform_core.identity.api")""",
        )
        self.assertTrue(any("IMPORT" in e for e in self.errors()))
        self.write(
            "shell/api.py",
            """import importlib
importlib.import_module("openai")""",
        )
        self.assertTrue(any("PROVIDER" in e for e in self.errors()))

    def test_foreign_writes_are_rejected(self):
        for code in [
            """import frappe
frappe.db.set_value("Identity", "demo", "enabled", 1)""",
            """from frappe import db
db.set_value("Identity", "demo", "enabled", 1)""",
            """import frappe as f
f.delete_doc("Identity", "demo")""",
            """import frappe
frappe.db.delete("Identity", {"name": "demo"})""",
            """import frappe
doc = frappe.get_doc("Identity", "demo")
doc.save()""",
            """import frappe
doc: object = frappe.get_doc("Identity", "demo")
doc.save()""",
            """import frappe
frappe.get_doc({"doctype": "Identity"}).insert()""",
            """import frappe
doc = frappe.new_doc("Identity")
doc.db_set("enabled", 1)""",
            """import frappe
frappe.get_doc(doctype="Identity", name="demo").save()""",
        ]:
            with self.subTest(code=code):
                self.write("shell/api.py", code)
                self.assertTrue(any("WRITE" in e for e in self.errors()))

    def test_owned_writes_and_foreign_reads_are_allowed(self):
        self.write(
            "identity/api.py",
            """import frappe
frappe.db.set_value("Identity", "demo", "enabled", 1)""",
        )
        self.write(
            "shell/api.py",
            """import frappe
doc = frappe.get_doc("Identity", "demo")
print(doc.name)""",
        )
        self.assertEqual(self.errors(), [])

    def test_api_paths_have_module_owner(self):
        self.write("api/auth.py", "import platform_core.shell.api")
        self.assertTrue(any("IMPORT" in e for e in self.errors()))

    def report(self, root=None):
        # Run the same command line that dev/bin/module-boundaries runs.
        output = io.StringIO()
        policy = self.root / "policy.json"
        policy.write_text(json.dumps(self.policy))
        arguments = ["--root", str(root or self.root), "--report"]
        if root is None:
            arguments += ["--policy", str(policy)]
        with contextlib.redirect_stdout(output):
            code = CHECKER.main(arguments)
        return code, json.loads(output.getvalue())

    def test_report_lists_owner_layer_and_reached_dependencies(self):
        self.write("ai/rules.py", "import json\nfrom platform_core.identity.api import resolve\n")
        self.write("shell/records.py", "import frappe\n\ndef load():\n    return frappe.get_all('ToDo')\n")
        self.write(
            "identity/api.py",
            "import frappe\n\n@frappe.whitelist()\ndef resolve():\n    return frappe.session.user\n",
        )
        # A folder named api does not make an entry point without a whitelisted function.
        self.write("api/helpers.py", "def total(values):\n    return sum(values)\n")
        code, report = self.report()

        self.assertEqual(code, 0)
        self.assertEqual(report["violations"], [])
        files = {entry["path"]: entry for entry in report["files"]}
        base = "apps/platform_core/platform_core/"
        self.assertEqual(
            files[base + "ai/rules.py"],
            {
                "path": base + "ai/rules.py",
                "module": "platform_core.ai.rules",
                "owner": "platform_core.ai",
                "layer": "business_logic",
                "modules": ["platform_core.identity"],
                "packages": [],
                "unowned_imports": [],
            },
        )
        self.assertEqual(files[base + "shell/records.py"]["layer"], "frappe_adapter")
        self.assertEqual(files[base + "shell/records.py"]["packages"], ["frappe"])
        self.assertEqual(files[base + "identity/api.py"]["layer"], "entry_point")
        self.assertEqual(files[base + "api/helpers.py"]["layer"], "business_logic")
        self.assertIsNone(files[base + "api/helpers.py"]["owner"])
        summary = report["summary"]
        self.assertEqual(summary["files"], 4)
        self.assertEqual(summary["unowned"], 1)
        self.assertEqual(summary["layers"], {"business_logic": 2, "entry_point": 1, "frappe_adapter": 1})
        self.assertEqual(summary["owners"]["platform_core.ai"], 1)

    def test_report_shows_skipped_files_and_repeats_the_same_count(self):
        self.write("shell/api.py", "def invalid(")
        self.write("shell/page.html", "<p>demo</p>")
        self.write("shell/tests/test_api.py", "import frappe\n")
        code, first = self.report()
        _, second = self.report()

        self.assertEqual(code, 1)
        self.assertEqual(first, second)
        skipped = {entry["path"]: entry["reason"] for entry in first["skipped"]}
        base = "apps/platform_core/platform_core/"
        self.assertEqual(skipped[base + "shell/api.py"], "syntax_error")
        self.assertEqual(skipped[base + "shell/page.html"], "not_python")
        self.assertEqual(skipped[base + "identity/doctype/identity/identity.json"], "not_python")
        self.assertEqual(first["summary"]["skipped"], {"not_python": 2, "syntax_error": 1, "test": 1})
        self.assertEqual(skipped[base + "shell/tests/test_api.py"], "test")
        self.assertNotIn(base + "shell/api.py", [entry["path"] for entry in first["files"]])

    def test_repository_report_counts_every_backend_file_once(self):
        code, first = self.report(DEV.parent)
        self.assertEqual(code, 1 if first["violations"] else 0)
        paths = [entry["path"] for entry in first["files"] + first["skipped"]]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(len(paths), len(CHECKER.backend_files(DEV.parent)))
        self.assertEqual(first["summary"]["files"], len(first["files"]))
        self.assertIn("apps/platform_core/platform_core/hooks.py", paths)
        layers = {entry["layer"] for entry in first["files"]}
        self.assertTrue({"business_logic", "frappe_adapter", "entry_point"} <= layers)

    def test_invalid_python_fails_closed(self):
        self.write("shell/api.py", "def invalid(")
        self.assertTrue(any("SYNTAX" in e for e in self.errors()))

    def add_domains(self):
        self.policy["upstream_writers"] = ["frappe", "erpnext"]
        self.policy["domains"] = {
            "identity": {
                "term": "Identity: the verified sign-in account of a user.",
                "writer": "platform_core.identity",
                "doctypes": ["Identity"],
                "commands": ["platform_core.identity.api.provision"],
                "events": ["Identity.after_insert"],
            },
            "person": {
                "term": "Person: a natural person recorded as a Contact.",
                "writer": "frappe",
                "erasure_adapters": ["platform_core.identity"],
                "doctypes": ["Contact"],
                "commands": ["POST /api/resource/Contact"],
                "events": ["Contact.on_update"],
            },
            "crm": {
                "term": "Customer: a party the tenant sells to.",
                "writer": "erpnext",
                "doctypes": ["Customer"],
                "commands": ["POST /api/resource/Customer"],
                "events": ["Customer.after_insert"],
            },
        }

    def test_fixture_domains_are_clean(self):
        self.add_domains()
        self.assertEqual(self.errors(), [])

    def test_conflicting_writers_are_rejected(self):
        self.add_domains()
        self.policy["domains"]["tenant"] = {
            "term": "Tenant: the customer that owns one site.",
            "writer": "platform_core.shell",
            "doctypes": ["Customer"],
            "commands": [],
            "events": [],
        }
        self.assertTrue(any("OWNER Customer" in e for e in self.errors()), self.errors())

        del self.policy["domains"]["tenant"]
        self.policy["domains"]["crm"]["doctypes"].append("Identity")
        self.assertTrue(any("OWNER Identity" in e for e in self.errors()), self.errors())

    def test_record_type_path_must_match_the_domain_writer(self):
        self.add_domains()
        self.policy["domains"]["identity"]["writer"] = "platform_core.shell"
        self.policy["domains"]["identity"]["commands"] = []
        self.assertTrue(any("OWNER Identity" in e for e in self.errors()), self.errors())

    def test_new_unowned_record_type_is_rejected(self):
        self.add_domains()
        self.write(
            "billing/doctype/plt_ledger/plt_ledger.json",
            json.dumps({"doctype": "DocType", "name": "PLT Ledger", "module": "Billing"}),
        )
        self.assertTrue(any("UNOWNED PLT Ledger" in e for e in self.errors()), self.errors())

    def test_domain_record_cannot_take_fields_from_another_module(self):
        self.add_domains()
        for code in [
            """from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
create_custom_fields({"Customer": [{"fieldname": "collection_note"}]})""",
            """from frappe.custom.doctype.custom_field.custom_field import create_custom_field
create_custom_field("Customer", {"fieldname": "ledger_code"})""",
            """from frappe.custom.doctype.property_setter.property_setter import make_property_setter
make_property_setter("Customer", "customer_name", "reqd", 0, "Check")""",
        ]:
            with self.subTest(code=code):
                self.write("shell/api.py", code)
                self.assertTrue(any("FIELD" in e for e in self.errors()), self.errors())
        self.write("shell/api.py", "")
        self.write(
            "shell/custom/customer.json",
            json.dumps({"doctype": "Customer", "custom_fields": [{"dt": "Customer", "fieldname": "x"}]}),
        )
        self.assertTrue(any("FIELD" in e for e in self.errors()), self.errors())

    def test_property_setter_records_reject_changes_to_foreign_fields(self):
        self.add_domains()
        setter = {"doc_type": "Customer", "field_name": "customer_name", "property": "reqd", "value": "0"}
        record = {"doctype": "Property Setter", **setter}
        for path, document in {
            "shell/custom/customer.json": {"custom_fields": [], "property_setters": [setter]},
            "shell/fixtures/property_setter.json": [record],
            "shell/custom/single.json": record,
        }.items():
            with self.subTest(path=path):
                self.write(path, json.dumps(document))
                self.assertTrue(any("FIELD" in e and "Customer" in e for e in self.errors()), self.errors())
                self.write(path, "[]")
        # A record of another type may also have a `doc_type` field. It changes no field.
        report = {"doctype": "Custom Report", "doc_type": "Customer"}
        self.write("shell/fixtures/other.json", json.dumps([report]))
        self.assertEqual(self.errors(), [])

    def test_field_records_respect_the_owner_of_a_type_without_a_domain(self):
        # The fixture path sorts before and after the record type's own path.
        for path in ("ai/custom/setter.json", "shell/custom/setter.json"):
            for row in ({"doc_type": "Identity"}, {"dt": "Identity"}):
                with self.subTest(path=path, row=row):
                    self.write(path, json.dumps([row]))
                    found = self.errors()
                    self.assertTrue(
                        any("FIELD" in e and "Identity owned by platform_core.identity" in e for e in found),
                        found,
                    )
                    self.write(path, "[]")
        # The owner may change its own type. A type of an app outside the repository has no known owner.
        self.write("identity/custom/setter.json", json.dumps([{"doc_type": "Identity"}]))
        self.write("shell/custom/setter.json", json.dumps([{"doc_type": "Team"}]))
        self.assertEqual(self.errors(), [])

    def test_upstream_domain_record_rejects_foreign_writes(self):
        self.add_domains()
        self.write(
            "shell/api.py",
            """import frappe
frappe.db.set_value("Customer", "demo", "customer_name", "Demo")""",
        )
        self.assertTrue(any("WRITE" in e and "Customer" in e for e in self.errors()), self.errors())
        self.write("shell/api.py", "")
        self.write(
            "identity/erasure.py",
            """import frappe
frappe.db.set_value("Contact", "demo", "first_name", "Deleted")""",
        )
        self.assertEqual(self.errors(), [])
        self.write("shell/api.py", 'import frappe\nfrappe.db.set_value("Contact", "demo", "first_name", "X")')
        self.assertTrue(any("WRITE" in e and "Contact" in e for e in self.errors()), self.errors())

    def test_domain_contract_needs_term_open_commands_and_events(self):
        cases = [
            ("term", ""),
            ("writer", "billing"),
            ("commands", ["platform_core.identity.internal.provision"]),
            ("commands", ["POST /api/resource/Customer"]),
            ("events", ["Customer.after_insert"]),
            ("events", ["Identity.renamed_by_hand"]),
        ]
        for key, broken in cases:
            with self.subTest(key=key, broken=broken):
                self.add_domains()
                self.policy["domains"]["identity"][key] = broken
                self.assertTrue(any("DOMAIN identity" in e for e in self.errors()), self.errors())

    def test_business_domains_keep_company_apart_from_tenant(self):
        policy = json.loads((DEV / "module-boundaries.json").read_text())
        domains = policy["domains"]
        self.assertLessEqual(
            {"identity", "tenant", "person", "crm", "collection", "accounting"}, set(domains)
        )
        self.assertIn("Company", domains["accounting"]["doctypes"])
        self.assertNotIn("Company", domains["tenant"]["doctypes"])
        self.assertIn("Customer", domains["crm"]["doctypes"])
        self.assertNotIn("Customer", domains["collection"]["doctypes"])
        for name, domain in domains.items():
            with self.subTest(domain=name):
                self.assertTrue(domain["term"] and domain["writer"] and domain["events"])
        self.assertEqual(CHECKER.domain_errors(policy, {}), [])

    def test_command_line_gate_fails_on_conflicting_writer_and_unowned_record_type(self):
        self.add_domains()
        policy_path = self.root / "policy.json"
        cases = {
            "OWNER Customer": lambda: self.policy["domains"]["identity"]["doctypes"].append("Customer"),
            "UNOWNED PLT Ledger": lambda: self.write(
                "billing/doctype/plt_ledger/plt_ledger.json",
                json.dumps({"doctype": "DocType", "name": "PLT Ledger"}),
            ),
        }
        for expected, change in cases.items():
            with self.subTest(expected=expected):
                self.add_domains()
                change()
                policy_path.write_text(json.dumps(self.policy))
                arguments = ["check_boundaries.py", "--root", str(self.root), "--policy", str(policy_path)]
                output = io.StringIO()
                with mock.patch.object(sys, "argv", arguments), contextlib.redirect_stdout(output):
                    exit_code = CHECKER.main()
                self.assertEqual(exit_code, 1, output.getvalue())
                self.assertIn(expected, output.getvalue())

    def test_test_fixtures_may_seed_upstream_records(self):
        self.add_domains()
        self.write(
            "shell/tests/test_seed.py",
            """import frappe
frappe.get_doc({"doctype": "Customer", "customer_name": "Demo"}).insert()""",
        )
        self.assertEqual(self.errors(), [])
        self.write(
            "shell/tests/test_seed.py", 'import frappe\nfrappe.db.set_value("Identity", "demo", "x", 1)'
        )
        self.assertTrue(any("WRITE" in e for e in self.errors()), self.errors())


if __name__ == "__main__":
    unittest.main()
