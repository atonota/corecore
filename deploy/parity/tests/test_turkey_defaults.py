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

# The setup wizard of Frappe writes these four fields for this country: three decimal places, its
# own rounding, and the date and time format of the Country record. The wizard saves the page,
# and the save writes each of the four as a site default too.
WIZARD_SETTINGS = {"float_precision": "3", "rounding_method": "Banker's Rounding",
                   "date_format": "dd-mm-yyyy", "time_format": "HH:mm:ss"}
# What the trial finds on a site that holds the fields and the defaults of the wizard.
WIZARD_FINDINGS = sorted(
    [("wrong setting", f"System Settings {name} is {held!r}, not {turkey_defaults.EXPECTED[name]!r}")
     for name, held in WIZARD_SETTINGS.items()]
    + [("wrong default", f"the site default {name} is {held!r}, not {turkey_defaults.EXPECTED[name]!r}")
       for name, held in WIZARD_SETTINGS.items()])

# Reads the fields of System Settings and the site defaults that the second argument names.
HELD_PROBE = OPEN_SITE + r"""
names = json.loads(sys.argv[2])
try:
    held = {
        "settings": {name: frappe.db.get_single_value("System Settings", name, cache=False)
                     for name in names["settings"]},
        "defaults": {name: frappe.db.get_default(name) for name in names["defaults"]},
    }
finally:
    frappe.destroy()
print(json.dumps(held))
"""

# Writes the fields of System Settings and the site defaults that the second argument holds.
WRITE_PROBE = OPEN_SITE + r"""
wanted = json.loads(sys.argv[2])
try:
    for name, held in wanted["defaults"].items():
        frappe.db.set_default(name, held)
    if wanted["settings"]:
        frappe.db.set_single_value("System Settings", wanted["settings"])
    frappe.db.commit()
finally:
    frappe.destroy()
print(json.dumps("written"))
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
    """The trial passes on the site, and fails after a write that the migration and the hook repair."""

    @classmethod
    def setUpClass(cls):
        cls.site = parity.sites()[0]
        # A new environment is not migrated yet, and only a migration writes the country defaults.
        cls.migrate()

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

    def findings(self):
        return sorted((finding["kind"], finding["what"]) for finding in self.trial()["findings"])

    def language(self):
        state = self.probe(STATE_PROBE)
        return state["language"], state["default_language"]

    def write(self, wanted):
        """Write <wanted> to the site. When the test ends the site gets back what it held."""
        names = {kind: sorted(wanted[kind]) for kind in ("settings", "defaults")}
        held = self.probe(HELD_PROBE, json.dumps(names))
        # The hook that the test checks does not repair the site for the next test: a broken
        # hook would leave the written values there.
        self.addCleanup(self.probe, WRITE_PROBE, json.dumps(held))
        self.probe(WRITE_PROBE, json.dumps(wanted))
        self.assertEqual(self.probe(HELD_PROBE, json.dumps(names)), wanted)

    def write_wizard_settings(self):
        self.write({"settings": WIZARD_SETTINGS, "defaults": WIZARD_SETTINGS})

    def write_another_language(self):
        """Give the site a language that no hook would choose.

        An earlier test file migrates this site too. A migration that set the language has then
        set it before this test reads it, so the test cannot rely on the language it finds.
        """
        other = "en-GB" if self.language()[0] == "de" else "de"
        self.write({"settings": {"language": other}, "defaults": {}})

    def test_trial_passes_after_a_migration(self):
        self.migrate()
        report = self.trial()
        self.assertEqual(report["findings"], [])
        self.assertEqual(sorted(report["sites"]), sorted(parity.sites()))
        entry = report["sites"][self.site]
        self.assertEqual(entry["settings"], turkey_defaults.EXPECTED)
        self.assertEqual(entry["defaults"], turkey_defaults.EXPECTED)
        # The environment installs ERPNext, so the trial reads the company defaults here.
        self.assertEqual(
            entry["company"], {"country": "Türkiye", "default_currency": "TRY", "currency_enabled": True})
        self.assertEqual(list(turkey_defaults.lines(report))[-1], "PASS")

    def test_migration_puts_back_what_the_setup_wizard_writes_and_keeps_the_language(self):
        self.write_wizard_settings()
        self.write_another_language()
        language = self.language()
        self.assertEqual(self.findings(), WIZARD_FINDINGS)
        self.migrate()
        self.assertEqual(self.findings(), [])
        self.assertEqual(self.language(), language)

    def test_wizard_hook_puts_back_what_the_setup_wizard_writes(self):
        self.write_wizard_settings()
        self.assertEqual(self.findings(), WIZARD_FINDINGS)
        self.assertEqual(self.probe(HOOK_PROBE, HOOK), {"wizard": 1, "migration": 1})
        self.assertEqual(self.findings(), [])

    def test_second_run_of_the_hook_leaves_the_stamp_and_the_language_of_the_settings(self):
        # A migration of Frappe stamps System Settings by itself, so the hook is run alone here.
        self.probe(HOOK_PROBE, HOOK)
        before = self.probe(STATE_PROBE)
        self.probe(HOOK_PROBE, HOOK)
        self.assertEqual(self.probe(STATE_PROBE), before)

    def test_trial_leaves_the_stamp_and_the_language_of_the_settings(self):
        before = self.probe(STATE_PROBE)
        self.trial()
        self.assertEqual(self.probe(STATE_PROBE), before)


if __name__ == "__main__":
    unittest.main()
