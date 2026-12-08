"""G-102 and G-107: scaffold, release files and record rules of HRMS TR (AJA-7178).

Written before the files. These checks read the source only, so GitHub CI runs them
without a Frappe bench. The running-site checks are in `hrms_tr/tests/test_scaffold.py`.
"""

import ast
import csv
import importlib.util
import json
import re
import unittest
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps/hrms_tr"
PACKAGE = APP / "hrms_tr"
MODULE = PACKAGE / "hrms_tr"
FIXTURES = PACKAGE / "fixtures"
CONTEXT = "hrms_tr"
RELEASE_STEPS = APP / "docs/release-steps.md"
HANDOFF = ROOT / "docs/handoff/hrms-tr-staging-install.md"
# G-107: Email and System Notification only. SMS waits for a Turkish provider.
CHANNELS = {"Email", "System Notification"}
# G-107: these record types have a module file mechanism. They never travel as fixtures.
MODULE_FILE_TYPES = {
    "DocType",
    "Workspace",
    "Workspace Sidebar",
    "Sidebar",
    "Print Format",
    "Report",
    "Notification",
    "Dashboard",
    "Number Card",
    "Server Script",
    "Client Script",
}


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def scrub(name):
    return name.replace(" ", "_").replace("-", "_").lower()


def unquote(text):
    return json.loads(text)


def catalogue(path):
    """Return {(context, message): translation} of a gettext file. Stdlib only."""
    entries, entry, key = {}, {}, None
    for line in [*path.read_text(encoding="utf-8").splitlines(), ""]:
        line = line.strip()
        if not line:
            if entry.get("msgid"):
                entries[(entry.get("msgctxt", ""), entry["msgid"])] = entry.get("msgstr", "")
            entry, key = {}, None
        elif line.startswith('"'):
            entry[key] += unquote(line)
        elif not line.startswith("#"):
            key, _, quoted = line.partition(" ")
            entry[key] = unquote(quoted)
    return entries


def csv_rows():
    with (PACKAGE / "translations/tr.csv").open(encoding="utf-8", newline="") as source:
        return [row for row in csv.reader(source) if row]


def hook(name):
    """Read one literal of hooks.py. The gate forbids imports there, so the file is not executed."""
    tree = ast.parse((PACKAGE / "hooks.py").read_text(encoding="utf-8"))
    return next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and node.targets[0].id == name
    )


def declared_fixtures():
    return hook("fixtures")


def matches(row, entry):
    """Apply the name conditions of a fixture declaration to one record."""

    def one(condition):
        field, operator, expected = condition
        actual = row.get(field)
        if operator == "like":
            return (
                expected.endswith("%") and "%" not in expected[:-1] and str(actual).startswith(expected[:-1])
            )
        if operator == "in":
            return actual in expected
        if operator == "=":
            return actual == expected
        raise AssertionError(f"Unsupported operator in a fixture filter: {operator}")

    filters = entry.get("filters") or []
    or_filters = entry.get("or_filters") or []
    return all(one(c) for c in filters) and (not or_filters or any(one(c) for c in or_filters))


def module_records(folder):
    return [
        json.loads(path.read_text(encoding="utf-8")) for path in sorted((MODULE / folder).glob("*/*.json"))
    ]


class ScaffoldFilesTest(unittest.TestCase):
    def test_dependencies_are_declared(self):
        project = tomllib.loads((APP / "pyproject.toml").read_text(encoding="utf-8"))
        bounds = project["tool"]["bench"]["frappe-dependencies"]
        self.assertEqual(set(bounds), {"frappe", "hrms"})
        for app, bound in bounds.items():
            with self.subTest(app=app):
                self.assertRegex(bound, r"^>=16\.\d+\.\d+,<17\.0\.0$")
        self.assertEqual(hook("required_apps"), ["hrms", "platform_core"])

    def test_po_catalogue_carries_every_csv_row(self):
        entries = catalogue(PACKAGE / "locale/tr.po")
        rows = csv_rows()
        self.assertTrue(rows)
        for row in rows:
            with self.subTest(message=row[0]):
                self.assertEqual(entries.get((row[2] if len(row) > 2 else "", row[0])), row[1])
        self.assertEqual(len(entries), len(rows))

    def test_app_ships_its_tests(self):
        names = {path.name for path in (PACKAGE / "tests").glob("test_*.py")}
        self.assertIn("test_scaffold.py", names)
        self.assertGreater(len(names), 1)

    def test_changelog_names_the_current_version(self):
        version = load(PACKAGE / "__init__.py").__version__
        text = (APP / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertRegex(text, rf"(?m)^## {re.escape(version)}\b")

    def test_release_steps_point_at_real_files(self):
        text = RELEASE_STEPS.read_text(encoding="utf-8")
        paths = set(re.findall(r"`((?:deploy|\.github|dev|docs|apps)/[^`\s]+)`", text))
        for needed in ("deploy/release.py", ".github/workflows/env-release.yml", "apps/hrms_tr/CHANGELOG.md"):
            self.assertIn(needed, paths)
        for path in sorted(paths):
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).exists())

    def test_staging_install_has_a_handoff_note(self):
        text = HANDOFF.read_text(encoding="utf-8")
        self.assertIn("not_run", text)
        self.assertIn("install-app hrms_tr", text)


class FixtureFilterTest(unittest.TestCase):
    def test_hooks_import_nothing(self):
        tree = ast.parse((PACKAGE / "hooks.py").read_text(encoding="utf-8"))
        self.assertFalse([node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))])

    def test_every_fixture_has_a_filter_and_a_file_prefix(self):
        fixtures = declared_fixtures()
        self.assertTrue(fixtures)
        for entry in fixtures:
            with self.subTest(entry=entry):
                self.assertIsInstance(entry, dict)
                self.assertTrue(entry.get("filters") or entry.get("or_filters"))
                self.assertRegex(entry.get("prefix", ""), r"^\d\d$")
                self.assertNotIn(entry["dt"], MODULE_FILE_TYPES)

    def test_shipped_files_are_the_files_the_export_writes(self):
        expected = {f"{entry['prefix']}_{scrub(entry['dt'])}.json" for entry in declared_fixtures()}
        self.assertEqual({path.name for path in FIXTURES.glob("*.json")}, expected)

    def test_every_shipped_record_passes_its_filter(self):
        for entry in declared_fixtures():
            rows = json.loads((FIXTURES / f"{entry['prefix']}_{scrub(entry['dt'])}.json").read_text("utf-8"))
            self.assertTrue(rows)
            for row in rows:
                with self.subTest(doctype=entry["dt"], name=row["name"]):
                    self.assertEqual(row["doctype"], entry["dt"])
                    self.assertTrue(matches(row, entry))

    def test_a_tenant_record_does_not_pass_a_filter(self):
        tenant_records = {
            "Role": "Tenant Field Officer",
            "PLT Access Rule": "Tenant Field Officer Leave Application",
            "Property Setter": "Leave Application-description-hidden",
            "Custom DocPerm": "a1b2c3d4e5",
        }
        entries = {entry["dt"]: entry for entry in declared_fixtures()}
        self.assertEqual(set(entries), set(tenant_records))
        for doctype, name in tenant_records.items():
            with self.subTest(doctype=doctype):
                self.assertFalse(matches({"doctype": doctype, "name": name}, entries[doctype]))


class ModuleRecordTest(unittest.TestCase):
    def test_sidebar_is_a_standard_module_file(self):
        records = module_records("sidebar")
        self.assertEqual(len(records), 1)
        sidebar = records[0]
        self.assertEqual(
            (sidebar["doctype"], sidebar["standard"], sidebar["app"], sidebar["module"]),
            ("Sidebar", 1, "hrms_tr", "HRMS TR"),
        )
        self.assertTrue(sidebar["items"])
        # Frappe 16.56 no longer imports the app-level folder of the old record type (O-81).
        self.assertFalse((PACKAGE / "workspace_sidebar").exists())

    def test_notifications_are_standard_module_files_on_allowed_channels(self):
        records = module_records("notification")
        self.assertTrue(records)
        for record in records:
            with self.subTest(name=record["name"]):
                self.assertEqual(
                    (record["doctype"], record["is_standard"], record["module"]),
                    ("Notification", 1, "HRMS TR"),
                )
                self.assertIn(record["channel"], CHANNELS)

    def test_notification_texts_have_turkish_rows(self):
        keys = {(row[0], row[2] if len(row) > 2 else "") for row in csv_rows() if row[1].strip()}
        call = re.compile(r"""_\(\s*"([^"]+)"\s*,\s*context\s*=\s*"([^"]+)"\s*\)""")
        found = set()
        for folder in sorted((MODULE / "notification").glob("*/")):
            for path in sorted(folder.iterdir()):
                if path.suffix == ".json":
                    record = json.loads(path.read_text(encoding="utf-8"))
                    text = f"{record.get('subject', '')}\n{record.get('message', '')}"
                elif path.suffix in {".md", ".html", ".py"}:
                    text = path.read_text(encoding="utf-8")
                else:
                    continue
                self.assertNotRegex(text, r"""_\(\s*"[^"]+"\s*\)""")
                found.update(call.findall(text))
        self.assertTrue(found)
        self.assertEqual({context for _message, context in found}, {CONTEXT})
        self.assertEqual(sorted(found - keys), [])


if __name__ == "__main__":
    unittest.main()
