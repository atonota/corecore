# SPDX-License-Identifier: MIT
"""CC-P250: reinstall Turkish VAT templates when ERPNext is installed on the site.

Acceptance criteria from task CC-P250:

- CC-P250-A: saving a Turkish company on a site with ERPNext installed creates the 20%, 10% and 1%
  VAT templates (Sales, Purchase and Item Tax Templates).
- CC-P250-B: installing tr_localization on a site without ERPNext finishes without error, and the
  Company.on_update hook is a no-op when ERPNext is absent.
- CC-P250-C: saving the company a second time creates no duplicate templates and leaves existing
  templates unchanged.
- Post-install (`after_install`) installs VAT templates for existing Turkish companies when ERPNext
  is installed, while keeping ERPNext optional.

All company names, addresses and users are synthetic.
"""

import ast
import importlib
import sys
import tomllib
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

APP_ROOT = Path(__file__).resolve().parents[1]
HOOKS_PATH = APP_ROOT / "tr_localization" / "hooks.py"
PYPROJECT_PATH = APP_ROOT / "pyproject.toml"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

ERP_DOCTYPES = frozenset(
    {
        "Account",
        "Company",
        "Item Tax Template",
        "Purchase Taxes and Charges Template",
        "Sales Taxes and Charges Template",
    }
)
TEMPLATE_DOCTYPES = (
    "Sales Taxes and Charges Template",
    "Purchase Taxes and Charges Template",
    "Item Tax Template",
)
TURKISH_LEAF_ACCOUNTS = (
    ("191.01.03", "Deductible VAT 1%"),
    ("191.01.04", "Deductible VAT 20%"),
    ("191.01.05", "Deductible VAT 10%"),
    ("391.01.03", "Calculated VAT 1%"),
    ("391.01.04", "Calculated VAT 20%"),
    ("391.01.05", "Calculated VAT 10%"),
)


def read_hooks() -> dict:
    tree = ast.parse(HOOKS_PATH.read_text(encoding="utf-8"), str(HOOKS_PATH))
    declarations = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target = statement.targets[0]
            if isinstance(target, ast.Name):
                declarations[target.id] = ast.literal_eval(statement.value)
    return declarations


class TrialRecord(dict):
    """In-memory Frappe document stand-in for isolated site sandboxes."""

    def __init__(self, site_db: TrialSiteDatabase, values: dict):
        super().__init__(values)
        self._site_db = site_db

    def __getattr__(self, key: str):
        return self.get(key)

    def __setattr__(self, key: str, attribute) -> None:
        if key.startswith("_"):
            super().__setattr__(key, attribute)
        else:
            self[key] = attribute

    def insert(self):
        return self._site_db.insert_record(self)

    def save(self):
        return self._site_db.save_record(self)


class TrialSiteDatabase:
    """In-memory database of one isolated trial site, with or without ERPNext tables."""

    def __init__(self, erpnext_enabled: bool):
        self.erpnext_enabled = erpnext_enabled
        self.records: dict[str, list[TrialRecord]] = {
            "Currency": [
                TrialRecord(
                    self,
                    {
                        "doctype": "Currency",
                        "name": "TRY",
                        "symbol": "TRY",
                        "symbol_on_right": 1,
                        "number_format": "#,###.##",
                        "fraction": "Cent",
                        "fraction_units": 100,
                        "smallest_currency_fraction_value": 0.01,
                    },
                )
            ],
            "Role": [TrialRecord(self, {"doctype": "Role", "name": "System Manager"})],
            "Custom DocPerm": [],
            # Every Frappe site has these tables. The CC-P381 profile step reads them.
            "DocType": [],
            "Workspace": [],
        }
        if erpnext_enabled:
            self.records["Role"].append(TrialRecord(self, {"doctype": "Role", "name": "Accounts Manager"}))
            for doctype in ERP_DOCTYPES:
                self.records[doctype] = []
        self.insert_count = 0

    def _require_doctype(self, doctype: str) -> list[TrialRecord]:
        if doctype not in self.records:
            raise LookupError(f"DocType {doctype!r} is not installed on this site.")
        return self.records[doctype]

    @staticmethod
    def _matches(record: dict, filters) -> bool:
        if isinstance(filters, str):
            return record.get("name") == filters
        return all(record.get(field) == expected for field, expected in filters.items())

    def exists(self, doctype: str, filters) -> bool:
        table = self._require_doctype(doctype)
        return any(self._matches(record, filters) for record in table)

    def get_value(self, doctype: str, filters, fieldname: str = "name"):
        table = self._require_doctype(doctype)
        for record in table:
            if self._matches(record, filters):
                return record.get(fieldname)
        return None

    def insert_record(self, record: TrialRecord) -> TrialRecord:
        doctype = record["doctype"]
        table = self._require_doctype(doctype)
        if not record.get("name"):
            if doctype == "Company":
                record["name"] = record["company_name"]
            elif "title" in record:
                record["name"] = f"{record['title']} - {record.get('company', 'SITE')}"
            else:
                record["name"] = f"{doctype}-{len(table) + 1}"
        stored = TrialRecord(self, dict(record))
        table.append(stored)
        self.insert_count += 1
        return stored

    def save_record(self, record: TrialRecord) -> TrialRecord:
        doctype = record["doctype"]
        table = self._require_doctype(doctype)
        for index, existing in enumerate(table):
            if existing.get("name") == record.get("name"):
                table[index] = TrialRecord(self, dict(record))
                return table[index]
        return self.insert_record(record)


class CCP250SiteSandbox:
    """Isolated Frappe site runner that invokes tr_localization through hooks.py."""

    def __init__(self, site_name: str, erpnext_enabled: bool):
        self.site_name = site_name
        self.erpnext_enabled = erpnext_enabled
        self.db = TrialSiteDatabase(erpnext_enabled=erpnext_enabled)
        self.custom_fields_created: list[dict] = []
        self.error_logs: list[tuple[str, str]] = []
        self.permissions = [
            TrialRecord(
                self.db,
                {
                    "doctype": "Custom DocPerm",
                    "parent": "Address",
                    "role": "System Manager",
                    "permlevel": 0,
                    "read": 1,
                    "write": 1,
                    "if_owner": 0,
                },
            )
        ]
        if erpnext_enabled:
            self.permissions.append(
                TrialRecord(
                    self.db,
                    {
                        "doctype": "Custom DocPerm",
                        "parent": "Address",
                        "role": "Accounts Manager",
                        "permlevel": 0,
                        "read": 1,
                        "write": 1,
                        "if_owner": 0,
                    },
                )
            )
        self.db.records["Custom DocPerm"] = self.permissions
        self.frappe = self._build_frappe()

    def _installed_apps(self) -> list[str]:
        apps = ["frappe", "tr_localization"]
        if self.erpnext_enabled:
            apps.insert(1, "erpnext")
        return apps

    def _get_doc(self, doctype_or_values, filters=None):
        if isinstance(doctype_or_values, dict):
            return TrialRecord(self.db, dict(doctype_or_values))
        table = self.db._require_doctype(doctype_or_values)
        for record in table:
            if self.db._matches(record, filters):
                return record
        raise LookupError(f"{doctype_or_values} not found for {filters!r}")

    def _get_all(self, doctype: str, filters=None, pluck: str | None = None):
        table = self.db._require_doctype(doctype)
        matched = [record for record in table if not filters or self.db._matches(record, filters)]
        if pluck:
            return [record.get(pluck) for record in matched]
        return matched

    def _add_permission(self, doctype: str, role: str, permlevel: int = 0) -> None:
        if not any(
            rule.role == role and rule.permlevel == permlevel and not rule.if_owner
            for rule in self.permissions
        ):
            self.permissions.append(
                TrialRecord(
                    self.db,
                    {
                        "doctype": "Custom DocPerm",
                        "parent": doctype,
                        "role": role,
                        "permlevel": permlevel,
                        "read": 1,
                        "write": 0,
                        "if_owner": 0,
                    },
                )
            )

    def _build_frappe(self) -> types.ModuleType:
        runtime = types.ModuleType("frappe")
        runtime._ = lambda message, context=None: message
        runtime.ValidationError = ValueError
        runtime.PermissionError = PermissionError
        runtime.local = SimpleNamespace(site=self.site_name)
        runtime.session = SimpleNamespace(user="Administrator")
        runtime.conf = {}
        runtime.db = self.db
        runtime.get_installed_apps = self._installed_apps
        runtime.get_doc = self._get_doc
        runtime.get_all = self._get_all
        runtime.get_meta = lambda _doctype: SimpleNamespace(permissions=self.permissions, fields=[])
        runtime.log_error = lambda title="", message="": self.error_logs.append((title, message))

        def fail(message, exc=ValueError):
            raise exc(message)

        runtime.throw = fail
        return runtime

    def _module_patches(self) -> dict[str, object]:
        permissions_mod = types.ModuleType("frappe.permissions")
        permissions_mod.add_permission = self._add_permission
        permissions_mod.setup_custom_perms = lambda _doctype: None

        custom_field_mod = types.ModuleType("frappe.custom.doctype.custom_field.custom_field")
        custom_field_mod.create_custom_fields = lambda spec: self.custom_fields_created.append(spec)

        return {
            "frappe": self.frappe,
            "frappe.permissions": permissions_mod,
            "frappe.custom": types.ModuleType("frappe.custom"),
            "frappe.custom.doctype": types.ModuleType("frappe.custom.doctype"),
            "frappe.custom.doctype.custom_field": types.ModuleType("frappe.custom.doctype.custom_field"),
            "frappe.custom.doctype.custom_field.custom_field": custom_field_mod,
        }

    def _invoke_dotted(self, dotted_path: str, *args):
        with patch.dict(sys.modules, self._module_patches()):
            for loaded in list(sys.modules):
                if loaded == "tr_localization" or loaded.startswith("tr_localization."):
                    del sys.modules[loaded]
            module_name, attr_name = dotted_path.rsplit(".", 1)
            target_module = importlib.import_module(module_name)
            return getattr(target_module, attr_name)(*args)

    def seed_turkish_chart_accounts(self, company_name: str, abbr: str) -> None:
        for account_number, label in TURKISH_LEAF_ACCOUNTS:
            if not self.db.exists("Account", {"company": company_name, "account_number": account_number}):
                self.db.insert_record(
                    TrialRecord(
                        self.db,
                        {
                            "doctype": "Account",
                            "name": f"{account_number} - {label} - {abbr}",
                            "company": company_name,
                            "account_number": account_number,
                            "is_group": 0,
                            "account_type": "Tax",
                            "disabled": 0,
                        },
                    )
                )

    def save_company(
        self,
        company_name: str = "CC-P250 Example Co",
        abbr: str = "CCP250",
        country: str = "Türkiye",
        chart_of_accounts: str = "Turkey - Chart of Accounts",
    ) -> TrialRecord:
        """Save Company as ERPNext and Frappe Document.run_method('on_update') do."""
        existing = self.db.exists("Company", company_name) if "Company" in self.db.records else False
        company = TrialRecord(
            self.db,
            {
                "doctype": "Company",
                "name": company_name,
                "company_name": company_name,
                "abbr": abbr,
                "country": country,
                "default_currency": "TRY",
                "chart_of_accounts": chart_of_accounts,
            },
        )
        if self.erpnext_enabled:
            if existing:
                company = self.db.save_record(company)
            else:
                company = self.db.insert_record(company)
            if chart_of_accounts == "Turkey - Chart of Accounts":
                self.seed_turkish_chart_accounts(company_name, abbr)

        declarations = read_hooks()
        company_events = declarations.get("doc_events", {}).get("Company", {})
        hook_target = company_events.get("on_update")
        if isinstance(hook_target, str):
            self._invoke_dotted(hook_target, company, "on_update")
        elif isinstance(hook_target, list):
            for entry in hook_target:
                self._invoke_dotted(entry, company, "on_update")
        return company

    def install_app(self) -> None:
        """Run the configured after_install hook of tr_localization."""
        declarations = read_hooks()
        self._invoke_dotted(declarations["after_install"])


class TestCCP250VatTemplates(unittest.TestCase):
    def test_cc_p250_a_saving_turkish_company_with_erpnext_creates_vat_templates(self):
        sandbox = CCP250SiteSandbox("cc-p250-erp.localhost", erpnext_enabled=True)
        company = sandbox.save_company()

        for doctype in TEMPLATE_DOCTYPES:
            templates = [row for row in sandbox.db.records[doctype] if row["company"] == company.name]
            self.assertEqual(len(templates), 3, f"Expected 3 templates for {doctype}")
            self.assertEqual(
                {row["title"] for row in templates},
                {"TRL VAT 20", "TRL VAT 10", "TRL VAT 1"},
            )
            rate_field = "tax_rate" if doctype == "Item Tax Template" else "rate"
            self.assertEqual({row["taxes"][0][rate_field] for row in templates}, {20, 10, 1})
            if doctype != "Item Tax Template":
                self.assertTrue(all(row["is_default"] == 0 for row in templates))

    def test_cc_p250_b_installing_without_erpnext_finishes_without_error(self):
        sandbox = CCP250SiteSandbox("cc-p250-plain.localhost", erpnext_enabled=False)
        sandbox.install_app()

        currency = sandbox.db.records["Currency"][0]
        self.assertEqual(currency["symbol"], "₺")
        self.assertEqual(currency["fraction"], "Kuruş")
        self.assertEqual(len(sandbox.custom_fields_created), 1)
        for doctype in ERP_DOCTYPES:
            self.assertNotIn(doctype, sandbox.db.records)

        # Even if a Company.on_update event fires without ERPNext, the hook must do nothing.
        declarations = read_hooks()
        hook_target = declarations.get("doc_events", {}).get("Company", {}).get("on_update")
        self.assertEqual(hook_target, "tr_localization.company.install_tax_templates")
        sandbox.save_company()
        for doctype in ERP_DOCTYPES:
            self.assertNotIn(doctype, sandbox.db.records)

    def test_cc_p250_c_saving_company_a_second_time_creates_no_new_templates(self):
        sandbox = CCP250SiteSandbox("cc-p250-repeat.localhost", erpnext_enabled=True)
        company = sandbox.save_company()

        sales_templates = sandbox.db.records["Sales Taxes and Charges Template"]
        custom_description = "Existing operator VAT text"
        sales_templates[0]["taxes"][0]["description"] = custom_description
        writes_after_first_save = sandbox.db.insert_count

        sandbox.save_company()

        self.assertEqual(sandbox.db.insert_count, writes_after_first_save)
        for doctype in TEMPLATE_DOCTYPES:
            templates = [row for row in sandbox.db.records[doctype] if row["company"] == company.name]
            self.assertEqual(len(templates), 3)
        self.assertEqual(sales_templates[0]["taxes"][0]["description"], custom_description)

    def test_post_install_with_erpnext_installs_templates_for_existing_turkish_companies(self):
        sandbox = CCP250SiteSandbox("cc-p250-preexisting.localhost", erpnext_enabled=True)
        sandbox.db.insert_record(
            TrialRecord(
                sandbox.db,
                {
                    "doctype": "Company",
                    "name": "Existing Turkish Co",
                    "company_name": "Existing Turkish Co",
                    "abbr": "ETC",
                    "country": "Türkiye",
                    "chart_of_accounts": "Turkey - Chart of Accounts",
                },
            )
        )
        sandbox.seed_turkish_chart_accounts("Existing Turkish Co", "ETC")
        sandbox.db.insert_record(
            TrialRecord(
                sandbox.db,
                {
                    "doctype": "Company",
                    "name": "Foreign Co",
                    "company_name": "Foreign Co",
                    "abbr": "FC",
                    "country": "Germany",
                    "chart_of_accounts": "Standard",
                },
            )
        )

        sandbox.install_app()

        for doctype in TEMPLATE_DOCTYPES:
            turkish_templates = [
                row for row in sandbox.db.records[doctype] if row["company"] == "Existing Turkish Co"
            ]
            foreign_templates = [row for row in sandbox.db.records[doctype] if row["company"] == "Foreign Co"]
            self.assertEqual(len(turkish_templates), 3)
            self.assertEqual(foreign_templates, [])

    def test_services_are_injected_through_constructors(self):
        sandbox = CCP250SiteSandbox("cc-p250-di.localhost", erpnext_enabled=False)
        with patch.dict(sys.modules, sandbox._module_patches()):
            for loaded in list(sys.modules):
                if loaded == "tr_localization" or loaded.startswith("tr_localization."):
                    del sys.modules[loaded]
            company_module = importlib.import_module("tr_localization.company")
            install_module = importlib.import_module("tr_localization.install")

        fake_runtime = SimpleNamespace(
            db=Mock(),
            get_all=Mock(return_value=[]),
            get_doc=Mock(),
            throw=Mock(side_effect=ValueError),
            get_installed_apps=lambda: ["frappe"],
        )
        tax_installer = company_module.TaxTemplateInstaller(
            runtime=fake_runtime,
            translate=lambda text: text,
            installed_apps=lambda: ["frappe"],
        )
        tax_installer.install_for_company(
            SimpleNamespace(
                name="Example",
                country="Türkiye",
                get=lambda _key, _default=None: "Turkey - Chart of Accounts",
            )
        )
        fake_runtime.db.exists.assert_not_called()

        currency_step = Mock()
        address_step = Mock()
        tax_step = Mock()
        status_step = Mock()
        app_installer = install_module.LocalizationInstaller(
            currency_installer=currency_step,
            address_field_installer=address_step,
            tax_installer=tax_step,
            status_field_installer=status_step,
        )
        app_installer.after_install()
        currency_step.assert_called_once_with()
        address_step.assert_called_once_with(first_install=True)
        tax_step.install_for_existing_companies.assert_called_once_with()
        status_step.assert_called_once_with()

    def test_erpnext_stays_optional_in_app_declarations(self):
        declarations = read_hooks()
        self.assertEqual(declarations["required_apps"], ["frappe"])
        pyproject = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
        bench_dependencies = pyproject.get("tool", {}).get("bench", {}).get("frappe-dependencies", {})
        self.assertNotIn("erpnext", bench_dependencies)


if __name__ == "__main__":
    unittest.main()
