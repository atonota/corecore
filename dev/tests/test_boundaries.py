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

    def test_ubiquitous_language_maps_terms_and_rejects_same_context_conflicts(self):
        policy = json.loads((DEV / "module-boundaries.json").read_text())
        domains = policy["domains"]
        self.assertLessEqual(
            {"identity", "tenant", "person", "workforce", "crm", "reseller", "collection", "accounting"},
            set(domains),
        )
        self.assertEqual(CHECKER.ubiquitous_language_errors(DEV.parent, policy), [])

        undefined_policy = json.loads(json.dumps(policy))
        undefined_policy["domains"]["crm"]["terms"] = ["customer", "shadow_partner"]
        undefined_errors = CHECKER.ubiquitous_language_errors(DEV.parent, undefined_policy)
        self.assertTrue(any("DOMAIN crm undefined business term shadow_partner" in e for e in undefined_errors))

        conflicting_policy = json.loads(json.dumps(policy))
        conflicting_policy["domains"]["tenant"]["terms"] = ["tenant", "Company"]
        conflicting_errors = CHECKER.ubiquitous_language_errors(DEV.parent, conflicting_policy)
        self.assertTrue(any("DOMAIN tenant conflicting term Company" in e for e in conflicting_errors))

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

    def add_app(self, app, hooks, frappe_dependencies=""):
        folder = self.root / "apps" / app
        (folder / app).mkdir(parents=True, exist_ok=True)
        (folder / app / "hooks.py").write_text(hooks)
        (folder / "pyproject.toml").write_text(
            f'[project]\nname = "{app}"\n\n[tool.bench.frappe-dependencies]\n{frappe_dependencies}'
        )

    def test_context_map_shows_identity_crm_and_accounting_links(self):
        # CC-P696 criterion A: the map comes from the module, domain and API ownership files.
        self.add_domains()
        self.policy["domains"]["accounting"] = {
            "term": "Accounting: the ledger of a company.",
            "writer": "erpnext",
            "doctypes": ["Sales Invoice"],
            "commands": ["POST /api/resource/Sales Invoice"],
            "events": ["Sales Invoice.on_submit"],
        }
        (self.root / "contracts").mkdir()
        (self.root / "contracts/api-ownership.json").write_text(
            json.dumps(
                {
                    "endpoints": [
                        {"endpoint": "platform_core.identity.api.provision", "version": "1.2.0"},
                        {"endpoint": "platform_core.identity.api.resolve", "version": "1.10.0"},
                    ]
                }
            )
        )
        self.write("ai/agent.py", "from platform_core.identity.api import resolve\n")
        self.add_app(
            "finance",
            'required_apps = ["frappe", "erpnext"]\n'
            'doc_events = {"Sales Invoice": {"on_submit": "finance.e_document.send"}}\n',
            'erpnext = ">=16.0.0,<17.0.0"\n',
        )
        self.add_app(
            "localization",
            'required_apps = ["frappe"]\n'
            'doc_events = {\n    "Customer": {"after_insert": "localization.party.tax_id"},\n}\n',
        )
        rows = CHECKER.context_map(self.root, self.policy)
        links = {(row["producer"], row["consumer"]): row for row in rows}

        identity = links[("platform_core.identity", "platform_core.ai")]
        self.assertEqual(identity["direction"], "consumer_calls_producer")
        self.assertEqual(identity["contract_version"], "1.10.0")
        self.assertFalse(identity["optional"])
        self.assertEqual(identity["translation"], ["apps/platform_core/platform_core/ai/agent.py"])
        self.assertEqual(identity["source"], "dev/module-boundaries.json")
        unused = links[("platform_core.model_gateway", "platform_core.ai")]
        self.assertEqual((unused["contract_version"], unused["translation"]), (None, []))

        crm = links[("erpnext", "localization")]
        self.assertEqual(crm["domain"], "crm")
        self.assertEqual(crm["direction"], "producer_notifies_consumer")
        self.assertTrue(crm["optional"])
        self.assertIsNone(crm["contract_version"])
        self.assertEqual(crm["translation"], ["localization.party.tax_id"])
        self.assertEqual(crm["source"], "apps/localization/localization/hooks.py:3")

        accounting = links[("erpnext", "finance")]
        self.assertEqual(accounting["domain"], "accounting")
        self.assertFalse(accounting["optional"])
        self.assertEqual(accounting["contract_version"], ">=16.0.0,<17.0.0")
        self.assertEqual(accounting["translation"], ["finance.e_document.send"])

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            policy = self.root / "policy.json"
            policy.write_text(json.dumps(self.policy))
            code = CHECKER.main(["--root", str(self.root), "--policy", str(policy), "--context-map"])
        self.assertEqual(code, 0)
        self.assertIn(accounting, json.loads(stdout.getvalue())["links"])

    def test_undeclared_access_reverse_dependency_and_owner_conflict_show_their_location(self):
        # CC-P696 criterion B: every finding names the file and the line.
        self.write("shell/api.py", "\nimport platform_core.identity.api\n")
        self.assertIn(
            "apps/platform_core/platform_core/shell/api.py:2 IMPORT "
            "platform_core.shell cannot depend on platform_core.identity",
            self.errors(),
        )

        self.policy["modules"]["platform_core.identity"] = ["platform_core.shell"]
        self.policy["modules"]["platform_core.shell"] = ["platform_core.identity"]
        self.policy["public_paths"]["platform_core.shell"] = ["platform_core.shell.api"]
        self.write("identity/api.py", "import platform_core.shell.api")
        self.assertIn(
            "apps/platform_core/platform_core/shell/api.py:2 CYCLE "
            "platform_core.identity -> platform_core.shell -> platform_core.identity",
            self.errors(),
        )

        self.add_domains()
        self.policy["domains"]["tenant"] = {
            "term": "Tenant: the customer that owns one site.",
            "writer": "platform_core.shell",
            "doctypes": ["Customer"],
            "commands": [],
            "events": [],
        }
        self.assertIn(
            "dev/module-boundaries.json:1 OWNER Customer has conflicting writers in domains crm, tenant",
            self.errors(),
        )



CRITERIA = (
    "bounded_context",
    "ubiquitous_language",
    "entity",
    "value_object",
    "aggregate",
    "aggregate_root",
    "domain_service",
    "repository",
    "domain_event",
    "context_map",
    "anti_corruption_layer",
)
PASSING_TEST = """import unittest


class QuantityTest(unittest.TestCase):
    def test_equal_values(self):
        self.assertEqual(1, 1)
"""


class DddEvidenceTests(unittest.TestCase):
    """CC-P697: every first-party app answers the eleven DDD criteria with a test or a reason."""

    def setUp(self):
        scratch = Path(os.environ.get("PANE_SCRATCH_DIR", DEV.parents[1] / ".pane/scratch"))
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for app in ("apps/platform_core", "libs/oidc_verify"):
            self.put(f"{app}/pyproject.toml", "[project]\n")
        self.put("apps/platform_core/platform_core/sdk/quantity.py", "VALUE = 1\n")
        self.put("apps/platform_core/platform_core/tests/test_quantity.py", PASSING_TEST)
        reason = {"not_applicable": "The library keeps no business record of its own."}
        self.policy = {
            "modules": {"platform_core.sdk": [], "oidc_verify": []},
            "forbidden_imports": [],
            "ddd": {
                "shared": {name: dict(reason) for name in CRITERIA if name != "value_object"},
                "apps": {
                    "platform_core": {
                        "value_object": {
                            "evidence": [
                                "apps/platform_core/platform_core/tests/test_quantity.py"
                                "::QuantityTest::test_equal_values"
                            ]
                        }
                    },
                    "oidc_verify": {"value_object": dict(reason)},
                },
            },
        }

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def ddd_errors(self):
        return [error for error in CHECKER.check(self.root, self.policy) if " DDD " in error]

    def evidence(self, reference):
        self.policy["ddd"]["apps"]["platform_core"]["value_object"] = {"evidence": [reference]}
        return self.ddd_errors()

    def test_complete_rows_pass_and_the_report_counts_each_result(self):
        self.assertEqual(self.ddd_errors(), [])
        report = CHECKER.report(self.root, self.policy)
        self.assertEqual(report["violations"], [])
        self.assertEqual(report["summary"]["ddd"], {"evidence": 1, "not_applicable": 21, "debt": 0})
        rows = report["ddd"]["platform_core"]
        self.assertEqual(sorted(rows), sorted(CRITERIA))
        self.assertEqual(rows["value_object"]["status"], "evidence")

    def test_every_first_party_app_and_module_needs_a_row_for_every_criterion(self):
        cases = {
            "DDD oidc_verify has no row": lambda ddd: ddd["apps"].pop("oidc_verify"),
            "DDD platform_core value_object has no evidence or reason": lambda ddd: ddd["apps"][
                "platform_core"
            ].pop("value_object"),
            "DDD unknown_app is not a first-party app": lambda ddd: ddd["apps"].setdefault(
                "unknown_app", {}
            ),
            "DDD platform_core unknown criterion layers": lambda ddd: ddd["apps"]["platform_core"].setdefault(
                "layers", {"not_applicable": "Layers are not one of the eleven criteria."}
            ),
            "DDD module billing belongs to no first-party app": lambda ddd: self.policy["modules"].setdefault(
                "billing", []
            ),
        }
        for expected, change in cases.items():
            with self.subTest(expected=expected):
                self.setUp()
                change(self.policy["ddd"])
                errors = self.ddd_errors()
                self.assertTrue(any(expected in error for error in errors), errors)

    def test_a_folder_a_missing_test_or_a_test_without_assertion_is_no_evidence(self):
        test_file = "apps/platform_core/platform_core/tests/test_quantity.py"
        for reference in (
            "apps/platform_core/platform_core/tests",
            "apps/platform_core/platform_core/sdk/quantity.py::VALUE",
            f"{test_file}::QuantityTest::test_missing",
            f"{test_file}::QuantityTest",
            "../outside.py::QuantityTest::test_equal_values",
        ):
            with self.subTest(reference=reference):
                errors = self.evidence(reference)
                self.assertTrue(any("is no evidence" in error for error in errors), errors)
        self.put(
            test_file,
            PASSING_TEST
            + "\n    def test_without_assertion(self):\n        self.log('done')\n"
            + "\n    def test_with_helper(self):\n        self.check_equal(1)\n"
            + "\n    def log(self, text):\n        print(text)\n"
            + "\n    def check_equal(self, value):\n        self.assertEqual(value, 1)\n",
        )
        errors = self.evidence(f"{test_file}::QuantityTest::test_without_assertion")
        self.assertTrue(any("makes no assertion" in error for error in errors), errors)
        # An assertion in a helper of the same test file counts.
        self.assertEqual(self.evidence(f"{test_file}::QuantityTest::test_with_helper"), [])

    def test_a_skipped_test_is_no_evidence(self):
        test_file = "apps/platform_core/platform_core/tests/test_quantity.py"
        reference = f"{test_file}::QuantityTest::test_equal_values"
        skipped_sources = {
            "method decorator": PASSING_TEST.replace(
                "    def test_equal_values", "    @unittest.skip('later')\n    def test_equal_values"
            ),
            "class decorator": PASSING_TEST.replace(
                "class QuantityTest", "@unittest.skipUnless(False, 'no site')\nclass QuantityTest"
            ),
            "skip call": PASSING_TEST.replace(
                "self.assertEqual(1, 1)", "self.skipTest('later')\n        self.assertEqual(1, 1)"
            ),
            "class setup": PASSING_TEST.replace(
                "    def test_equal_values",
                "    @classmethod\n    def setUpClass(cls):\n        raise unittest.SkipTest('no site')\n\n"
                "    def test_equal_values",
            ),
            "module skip": PASSING_TEST + "\nraise unittest.SkipTest('no site')\n",
            "expected failure": PASSING_TEST.replace(
                "    def test_equal_values", "    @unittest.expectedFailure\n    def test_equal_values"
            ),
        }
        for case, source in skipped_sources.items():
            with self.subTest(case=case):
                self.put(test_file, source)
                errors = self.evidence(reference)
                self.assertTrue(any("is skipped" in error for error in errors), errors)

    def test_a_sample_tree_without_apps_checks_only_the_import_rules(self):
        for project in self.root.glob("*/*/pyproject.toml"):
            project.unlink()
        self.policy["ddd"]["apps"].pop("oidc_verify")
        self.assertEqual(self.ddd_errors(), [])
        self.assertEqual(CHECKER.report(self.root, self.policy)["ddd"], {})

    def test_reasons_are_required_and_old_debt_is_counted_apart(self):
        self.policy["ddd"]["apps"]["oidc_verify"]["value_object"] = {"not_applicable": "n/a"}
        errors = self.ddd_errors()
        self.assertTrue(any("oidc_verify value_object needs a reason" in e for e in errors), errors)
        self.policy["ddd"]["apps"]["oidc_verify"]["value_object"] = {
            "evidence": [],
            "not_applicable": "The library keeps no business record of its own.",
        }
        errors = self.ddd_errors()
        self.assertTrue(any("needs exactly one of" in e for e in errors), errors)

        self.policy["ddd"]["apps"]["oidc_verify"]["value_object"] = {
            "debt": "Token claims are passed as a plain dict without a tested value type."
        }
        self.assertEqual(self.ddd_errors(), [])
        report = CHECKER.report(self.root, self.policy)
        self.assertEqual(report["summary"]["ddd"], {"evidence": 1, "not_applicable": 20, "debt": 1})
        self.assertEqual(report["ddd"]["oidc_verify"]["value_object"]["status"], "debt")
        output = io.StringIO()
        policy_path = self.root / "policy.json"
        policy_path.write_text(json.dumps(self.policy))
        arguments = ["check_boundaries.py", "--root", str(self.root), "--policy", str(policy_path)]
        with mock.patch.object(sys, "argv", arguments), contextlib.redirect_stdout(output):
            self.assertEqual(CHECKER.main(), 0)
        self.assertIn("DDD criteria: 1 evidence, 20 not applicable, 1 debt", output.getvalue())

    def test_repository_answers_every_criterion_for_every_first_party_app(self):
        policy = json.loads((DEV / "module-boundaries.json").read_text())
        report = CHECKER.report(DEV.parent, policy)
        self.assertEqual([error for error in report["violations"] if " DDD " in error], [])
        self.assertEqual(sorted(report["ddd"]), sorted(CHECKER.first_party_apps(DEV.parent)))
        for app, rows in report["ddd"].items():
            with self.subTest(app=app):
                self.assertEqual(sorted(rows), sorted(CRITERIA))
        value_object = report["ddd"]["platform_core"]["value_object"]
        self.assertEqual(value_object["status"], "evidence")
        test_file = "apps/platform_core/platform_core/tests/test_cc_p263.py::QuantityTest::"
        for name in (
            "test_cc_p263_a_one_mile_is_stored_with_its_base_value",
            "test_cc_p697_same_value_and_unit_are_equal_and_other_units_differ",
            "test_cc_p697_entered_precision_is_kept_and_the_value_is_immutable",
            "test_cc_p697_invalid_input_and_incompatible_addition_are_refused",
            "test_cc_p697_serialized_form_returns_the_same_value",
        ):
            self.assertIn(test_file + name, value_object["evidence"])

if __name__ == "__main__":
    unittest.main()
