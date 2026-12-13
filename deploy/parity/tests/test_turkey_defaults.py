# SPDX-License-Identifier: MIT
"""G-41 in the open live-like environment: the site holds the country defaults of the product.

Run with "deploy/parity/parity.py test" after "parity.py up". The checks are the steps of the
live trial deploy/live/turkey_defaults.py; this file runs them against the real site of the
environment and adds what only a test may do: it writes what the setup wizard writes, runs a
migration and runs the hook of the setup wizard.
Decision: the "karar" document of AJA-6558, class "ayar", row G-41.
"""

import json
import os
import sys
import unittest
from pathlib import Path

PARITY = Path(__file__).resolve().parents[1]
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(PARITY))
sys.path.insert(0, str(PARITY.parent / "live"))

import parity  # noqa: E402
import secret_files  # noqa: E402
import turkey_defaults  # noqa: E402

LIVE = os.environ.get("PARITY_LIVE") == "1"
HOOK = "platform_core.config.turkey_setup.apply"

OPEN_SITE = r"""
import json, os, sys
import frappe
site = sys.argv[1]
os.chdir("/home/frappe/frappe-bench/sites")
frappe.init(site)
frappe.connect()
"""

# The setup wizard of Frappe writes three decimal places and its own date format for this country.
WIZARD_SETTINGS = {"float_precision": "3", "date_format": "mm-dd-yyyy"}

# Reads the fields of System Settings that the second argument names.
HELD_PROBE = OPEN_SITE + r"""
try:
    held = {name: frappe.db.get_single_value("System Settings", name, cache=False)
            for name in json.loads(sys.argv[2])}
finally:
    frappe.destroy()
print(json.dumps(held))
"""

# Writes the fields of System Settings that the second argument holds.
WRITE_PROBE = OPEN_SITE + r"""
wanted = json.loads(sys.argv[2])
# Frappe adds its own stamps to the table that it gets, so the names are taken first.
names = sorted(wanted)
try:
    frappe.db.set_single_value("System Settings", wanted)
    frappe.db.commit()
finally:
    frappe.destroy()
print(json.dumps({"written": names}))
"""

# Frappe calls every "setup_wizard_complete" hook with the answers of the wizard. Only the hook of
# the product runs here; the hooks of the other apps would write their own first records again.
HOOK_PROBE = OPEN_SITE + r"""
hook = sys.argv[2]
try:
    listed = frappe.get_hooks("setup_wizard_complete").count(hook)
    after_migration = frappe.get_hooks("after_migrate").count(hook)
    frappe.get_attr(hook)({"country": "Türkiye"})
    frappe.db.commit()
finally:
    frappe.destroy()
print(json.dumps({"wizard": listed, "migration": after_migration}))
"""

STATE_PROBE = OPEN_SITE + r"""
try:
    state = {
        "modified": str(frappe.db.get_single_value("System Settings", "modified", cache=False)),
        "language": frappe.db.get_single_value("System Settings", "language", cache=False),
        "default_language": frappe.db.get_default("lang"),
    }
finally:
    frappe.destroy()
print(json.dumps(state))
"""


@unittest.skipUnless(LIVE, "needs the open environment: deploy/parity/parity.py test")
class CountryDefaultsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = parity.sites()[0]
        # The language is read before the migration of this class. A migration that set the
        # language would otherwise set it here, and every later reading would find the same one.
        cls.language_before_class_migration = cls.language()
        cls.migrate()
        cls.language_after_class_migration = cls.language()

    @classmethod
    def migrate(cls):
        migrated = parity.compose(
            "exec", "-T", "tenant-web", "bench", "--site", cls.site, "migrate", check=False, capture=True)
        if migrated.returncode != 0:
            raise AssertionError((migrated.stdout + migrated.stderr)[-2000:])

    @classmethod
    def probe(cls, code, *arguments):
        printed = parity.run_python("tenant-web", code, cls.site, *arguments)
        return json.loads(printed.strip().splitlines()[-1])

    def trial(self):
        return turkey_defaults.run_trial(secret_files.Docker(parity.docker_command()), parity.PROJECT)

    def write_wizard_settings(self):
        held = self.probe(HELD_PROBE, json.dumps(sorted(WIZARD_SETTINGS)))
        # Whatever the test does next, the site gets back what it held. The hook that the test
        # checks does not repair the site: a broken hook would leave the wizard settings there.
        self.addCleanup(self.probe, WRITE_PROBE, json.dumps(held))
        written = self.probe(WRITE_PROBE, json.dumps(WIZARD_SETTINGS))
        self.assertEqual(written, {"written": sorted(WIZARD_SETTINGS)})

    def write_another_language(self):
        """Give the site a language that no hook would choose; the former one comes back afterwards.

        An earlier test file migrates this site too. A migration that set the language has then
        set it before this class reads it, so the test cannot rely on the language it finds.
        """
        held = self.probe(HELD_PROBE, json.dumps(["language"]))
        self.addCleanup(self.probe, WRITE_PROBE, json.dumps(held))
        other = "en-GB" if held["language"] == "de" else "de"
        self.assertEqual(self.probe(WRITE_PROBE, json.dumps({"language": other})), {"written": ["language"]})

    def test_trial_passes_after_a_migration(self):
        report = self.trial()
        self.assertEqual(report["findings"], [])
        self.assertEqual(list(report["sites"]), [self.site])
        entry = report["sites"][self.site]
        self.assertEqual(entry["settings"], turkey_defaults.EXPECTED)
        self.assertEqual(entry["defaults"], turkey_defaults.EXPECTED)
        # The environment installs ERPNext, so the trial reads the company defaults here.
        self.assertEqual(
            entry["company"], {"country": "Türkiye", "default_currency": "TRY", "currency_enabled": True})
        self.assertEqual(list(turkey_defaults.lines(report))[-1], "PASS")

    @classmethod
    def language(cls):
        state = cls.probe(STATE_PROBE)
        return state["language"], state["default_language"]

    def test_migration_puts_back_what_the_setup_wizard_writes_and_keeps_the_language(self):
        self.assertEqual(self.language_after_class_migration, self.language_before_class_migration)
        self.write_wizard_settings()
        self.write_another_language()
        language = self.language()
        found = self.trial()["findings"]
        self.assertEqual([finding["kind"] for finding in found], ["wrong setting", "wrong setting"])
        self.assertEqual(
            sorted(finding["what"] for finding in found),
            ["System Settings date_format is 'mm-dd-yyyy', not 'dd.mm.yyyy'",
             "System Settings float_precision is '3', not '2'"])
        self.migrate()
        self.assertEqual(self.trial()["findings"], [])
        self.assertEqual(self.language(), language)

    def test_wizard_hook_puts_back_what_the_setup_wizard_writes(self):
        self.write_wizard_settings()
        self.assertEqual(len(self.trial()["findings"]), 2)
        self.assertEqual(self.probe(HOOK_PROBE, HOOK), {"wizard": 1, "migration": 1})
        self.assertEqual(self.trial()["findings"], [])

    def test_second_run_of_the_hook_changes_nothing(self):
        # A migration of Frappe stamps System Settings by itself, so the hook is run alone here.
        self.probe(HOOK_PROBE, HOOK)
        before = self.probe(STATE_PROBE)
        self.probe(HOOK_PROBE, HOOK)
        self.assertEqual(self.probe(STATE_PROBE), before)

    def test_trial_changes_nothing(self):
        before = self.probe(STATE_PROBE)
        self.trial()
        self.assertEqual(self.probe(STATE_PROBE), before)


if __name__ == "__main__":
    unittest.main()
