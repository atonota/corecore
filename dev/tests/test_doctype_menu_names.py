# SPDX-License-Identifier: MIT
"""Every document type of the tenant apps has a Turkish name that the menu can find.

Frappe translates sidebar labels without a context. A row that only has a context is not used there,
and the menu then shows the English source name.
These checks read the source only, so GitHub CI runs them without a Frappe bench. A new document type
without a Turkish name fails here.
"""

import ast
import csv
import json
import unittest
from collections import Counter
from pathlib import Path

APPS = Path(__file__).resolve().parents[2] / "apps"
TENANT_APPS = ("erpnext_bridge", "platform_core", "tr_localization")
# These apps run on the hosting control panel, so the tenant menu never shows their document types.
CONTROL_PANEL_APPS = ("press_tr", "press_tr_finance")
# Frappe translates "Mobile" and ERPNext translates "Reseller". "SDK" stays an abbreviation and
# "ERPNext Bridge" is a product name.
UNLISTED_MODULES = {"ERPNext Bridge", "Mobile", "Reseller", "SDK"}
TECHNICAL_PREFIXES = ("ERB ", "PLT ", "TRL ")

# Frappe and ERPNext leave these menu names without Turkish text. platform_core is installed last, so
# its rows are used for them. "Flow ..." and "Studio ..." names are product names and are not listed.
FRAMEWORK_NAMES = APPS / "platform_core/platform_core/translations/framework_menu_names.json"


def doctype_names(app):
    names = set()
    for path in (APPS / app).glob("**/doctype/*/*.json"):
        definition = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(definition, dict) and definition.get("doctype") == "DocType":
            names.add(definition["name"])
    return names


def is_turkish_name(source, text):
    """A copy of the source, with or without the technical prefix, is not a translation."""
    text = text.strip()
    copies = {source, *(source.removeprefix(prefix) for prefix in TECHNICAL_PREFIXES)}
    return bool(text) and text not in copies and not text.startswith(TECHNICAL_PREFIXES)


def csv_names(app):
    """Sources of the translated rows without a context in the CSV catalog."""
    path = APPS / app / app / "translations/tr.csv"
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as handle:
        return [
            row[0]
            for row in csv.reader(handle)
            if len(row) > 1 and is_turkish_name(row[0], row[1]) and not any(row[2:])
        ]


def po_names(app):
    """Sources of the translated one-line entries without a context in the PO catalog."""
    path = APPS / app / app / "locale/tr.po"
    if not path.is_file():
        return []
    names = []
    for entry in path.read_text(encoding="utf-8").split("\n\n"):
        values = {}
        for line in entry.splitlines():
            keyword, _, text = line.partition(" ")
            if keyword in ("msgctxt", "msgid", "msgstr"):
                values[keyword] = ast.literal_eval(text)
        source = values.get("msgid")
        reviewed = "#, fuzzy" not in entry and "msgctxt" not in values
        if source and reviewed and is_turkish_name(source, values.get("msgstr", "")):
            names.append(source)
    return names


class TestDoctypeMenuNames(unittest.TestCase):
    def test_every_app_is_listed(self):
        apps = {path.name for path in APPS.iterdir() if (path / path.name / "hooks.py").is_file()}
        self.assertEqual(apps, {*TENANT_APPS, *CONTROL_PANEL_APPS})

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

    def test_every_module_has_one_turkish_name(self):
        for app in TENANT_APPS:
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
