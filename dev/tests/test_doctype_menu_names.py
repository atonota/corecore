# SPDX-License-Identifier: MIT
"""Every document type and prefixed role of the tenant apps has a Turkish and an English name.

Frappe translates sidebar labels without a context. A row that only has a context is not used there,
and the menu then shows the English source name.
These checks read the source only, so GitHub CI runs them without a Frappe bench. A new document type
without a Turkish or an English name fails here.

The source name carries a technical prefix, such as "PLT AI Account". Frappe shows the source when the
English catalog has no row, so the English names need rows too.
"""

import ast
import csv
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

APPS = Path(__file__).resolve().parents[2] / "apps"
TENANT_APPS = ("customer_profiles", "erpnext_bridge", "platform_core", "tr_localization")
# These tenant apps define no document type or role of their own, so they have no menu name to translate.
MODULE_ONLY_APPS = ("corecore_suite", "customer_onboarding", "hrms_bridge")
# These apps run on the hosting control panel, so the tenant menu never shows their document types.
CONTROL_PANEL_APPS = ("press_tr", "press_tr_finance")
# Frappe translates "Mobile" and ERPNext translates "Reseller". "SDK" stays an abbreviation and
# "Corecore Suite", "ERPNext Bridge" and "HRMS Bridge" are product names.
UNLISTED_MODULES = {"Corecore Suite", "Customer Onboarding", "ERPNext Bridge", "HRMS Bridge", "Mobile", "Reseller", "SDK"}
TECHNICAL_PREFIXES = ("CPF ", "ERB ", "HRB ", "PLT ", "TRL ")
# ERPNext has its own document type with this name, so an app cannot use the bare name.
TAKEN_ENGLISH_NAMES = {"Operation"}

# Frappe and ERPNext leave these menu names without Turkish text. platform_core is installed last, so
# its rows are used for them. "Flow ..." and "Studio ..." names are product names and are not listed.
FRAMEWORK_NAMES = APPS / "platform_core/platform_core/translations/framework_menu_names.json"


def doctype_names(app, apps_dir=APPS):
    names = set()
    for path in (apps_dir / app).glob("**/doctype/*/*.json"):
        definition = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(definition, dict) and definition.get("doctype") == "DocType":
            names.add(definition["name"])
    return names


def role_names(app, apps_dir=APPS):
    """Roles that the app defines in its JSON files."""
    names = set()
    for path in (apps_dir / app).glob("**/*.json"):
        if "tests" in path.relative_to(apps_dir / app).parts:
            continue
        records = json.loads(path.read_text(encoding="utf-8"))
        entries = records if isinstance(records, list) else [records]
        for record in entries:
            if isinstance(record, dict) and record.get("doctype") == "Role":
                name = record.get("name") or record.get("role_name")
                if isinstance(name, str) and name:
                    names.add(name)
    return names


def prefixed_roles(app):
    """Roles that the app creates with a technical prefix in the name."""
    return {name for name in role_names(app) if name.startswith(TECHNICAL_PREFIXES)}


def is_turkish_name(source, text):
    """A copy of the source, with or without the technical prefix, is not a translation."""
    text = text.strip()
    copies = {source, *(source.removeprefix(prefix) for prefix in TECHNICAL_PREFIXES)}
    return bool(text) and text not in copies and not text.startswith(TECHNICAL_PREFIXES)


def is_english_name(source, text):
    """The name is readable: it has no technical prefix and is not the name of another app's type."""
    text = text.strip()
    return bool(text) and not text.startswith(TECHNICAL_PREFIXES) and text not in TAKEN_ENGLISH_NAMES


def csv_rows(app, language):
    """Source and text of the rows without a context in the CSV catalog."""
    path = APPS / app / app / f"translations/{language}.csv"
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as handle:
        return [(row[0], row[1]) for row in csv.reader(handle) if len(row) > 1 and not any(row[2:])]


def po_rows(app, language):
    """Source and text of the reviewed one-line entries without a context in the PO catalog."""
    path = APPS / app / app / f"locale/{language}.po"
    if not path.is_file():
        return []
    rows = []
    for entry in path.read_text(encoding="utf-8").split("\n\n"):
        values = {}
        for line in entry.splitlines():
            keyword, _, text = line.partition(" ")
            if keyword in ("msgctxt", "msgid", "msgstr"):
                values[keyword] = ast.literal_eval(text)
        source = values.get("msgid")
        if source and "#, fuzzy" not in entry and "msgctxt" not in values:
            rows.append((source, values.get("msgstr", "")))
    return rows


def csv_names(app):
    """Sources of the CSV rows with a Turkish name."""
    return [source for source, text in csv_rows(app, "tr") if is_turkish_name(source, text)]


def po_names(app):
    """Sources of the PO entries with a Turkish name."""
    return [source for source, text in po_rows(app, "tr") if is_turkish_name(source, text)]


def english_names(app):
    """Source and text of the rows with a readable English name."""
    rows = csv_rows(app, "en") + po_rows(app, "en")
    return [(source, text) for source, text in rows if is_english_name(source, text)]


class TestDoctypeMenuNames(unittest.TestCase):
    def test_every_app_is_listed(self):
        apps = {path.name for path in APPS.iterdir() if (path / path.name / "hooks.py").is_file()}
        self.assertEqual(apps, {*TENANT_APPS, *MODULE_ONLY_APPS, *CONTROL_PANEL_APPS})

    def test_module_only_apps_define_no_doctype_or_role(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            doctype_file = root / "sample_bridge/sample_bridge/hr/doctype/hrb_shift/hrb_shift.json"
            doctype_file.parent.mkdir(parents=True)
            doctype_file.write_text(json.dumps({"doctype": "DocType", "name": "HRB Shift"}), encoding="utf-8")
            role_file = root / "sample_bridge/sample_bridge/fixtures/roles.json"
            role_file.parent.mkdir(parents=True)
            role_file.write_text(json.dumps([{"doctype": "Role", "role_name": "Shift Viewer"}]), encoding="utf-8")
            self.assertEqual(doctype_names("sample_bridge", root), {"HRB Shift"})
            self.assertEqual(role_names("sample_bridge", root), {"Shift Viewer"})
        for app in MODULE_ONLY_APPS:
            with self.subTest(app=app):
                self.assertEqual(doctype_names(app), set())
                self.assertEqual(role_names(app), set())

    def test_a_copy_or_a_technical_prefix_is_not_a_turkish_name(self):
        for text in ("", " ", "PLT New Thing", "New Thing", "PLT Yeni Kayıt"):
            self.assertFalse(is_turkish_name("PLT New Thing", text), text)
        self.assertTrue(is_turkish_name("PLT New Thing", "Yeni Kayıt"))

    def test_every_doctype_has_one_turkish_name_without_a_context(self):
        for app in TENANT_APPS:
            with self.subTest(app=app):
                doctypes = doctype_names(app)
                rows = Counter(csv_names(app) + po_names(app))
                self.assertTrue(doctypes)
                self.assertEqual(sorted(name for name in doctypes if not rows[name]), [])
                self.assertEqual(sorted(name for name in doctypes if rows[name] > 1), [])

    def test_a_technical_prefix_or_a_taken_name_is_not_an_english_name(self):
        for text in ("", " ", "PLT New Thing", "Operation"):
            self.assertFalse(is_english_name("PLT New Thing", text), text)
        self.assertTrue(is_english_name("PLT New Thing", "New Thing"))

    def test_every_doctype_has_one_english_name_without_a_context(self):
        for app in TENANT_APPS:
            with self.subTest(app=app):
                rows = Counter(source for source, _text in english_names(app))
                self.assertEqual({name: rows[name] for name in doctype_names(app) if rows[name] != 1}, {})

    def test_every_prefixed_role_has_one_name_in_both_languages(self):
        self.assertIn("PLT AI Manager", prefixed_roles("platform_core"))
        for app in TENANT_APPS:
            with self.subTest(app=app):
                turkish = Counter(csv_names(app) + po_names(app))
                english = Counter(source for source, _text in english_names(app))
                roles = prefixed_roles(app)
                self.assertEqual(sorted(role for role in roles if turkish[role] != 1), [])
                self.assertEqual(sorted(role for role in roles if english[role] != 1), [])

    def test_two_records_or_roles_never_share_an_english_name(self):
        names = Counter(text for app in TENANT_APPS for _source, text in english_names(app))
        self.assertEqual([name for name, count in names.items() if count > 1], [])

    def test_every_module_has_one_turkish_name(self):
        for app in (*TENANT_APPS, *MODULE_ONLY_APPS):
            with self.subTest(app=app):
                modules = set((APPS / app / app / "modules.txt").read_text(encoding="utf-8").splitlines())
                rows = Counter(csv_names(app) + po_names(app))
                names = sorted(name for name in modules - UNLISTED_MODULES if name.strip())
                self.assertEqual([name for name in names if rows[name] != 1], [])

    def test_framework_menu_names_have_one_turkish_row(self):
        names = json.loads(FRAMEWORK_NAMES.read_text(encoding="utf-8"))["names"]
        rows = Counter(csv_names("platform_core"))
        self.assertTrue(names)
        self.assertEqual({name: rows[name] for name in names}, dict.fromkeys(names, 1))


if __name__ == "__main__":
    unittest.main()
