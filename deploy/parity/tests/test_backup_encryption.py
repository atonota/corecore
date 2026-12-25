"""G-49 in the open live-like environment: a backup opens only with the key of its site (AJA-6576).

Run with "deploy/parity/parity.py test" after "parity.py up". The checks are the steps of the
live trial deploy/live/backup_encryption.py; this file runs them against the real site of the
environment and adds what only a test may do: it writes known text into the site, turns the
backup switch on and off, and gives the site a backup key of its own choice.
Decision: the "karar" document of AJA-6558, class "dagitim", row G-49.
"""

import base64
import json
import os
import sys
import unittest
import uuid
from pathlib import Path

PARITY = Path(__file__).resolve().parents[1]
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(PARITY))
sys.path.insert(0, str(PARITY.parent / "live"))

import parity  # noqa: E402
import backup_encryption  # noqa: E402
import secret_files  # noqa: E402

LIVE = os.environ.get("PARITY_LIVE") == "1"
BENCH = "/home/frappe/frappe-bench"
PARTS = ("database", "private", "public")

# Reads what RESTORE needs and writes nothing: the backup switch, and whether the site holds a key.
# It never prints the key.
STATE = r"""
import json, os, sys
site = json.loads(sys.argv[1])["site"]
os.chdir("/home/frappe/frappe-bench/sites")
import frappe
frappe.init(site)
frappe.connect()
with open(os.path.join(site, "site_config.json")) as stream:
    had_key = "backup_encryption_key" in json.load(stream)
if os.path.lexists(os.path.join(site, "site_config.json.trial-key")):
    raise RuntimeError("Recover the interrupted trial before running again")
switch = int(frappe.db.get_single_value("System Settings", "encrypt_backup") or 0)
print("\n" + json.dumps({"switch": switch, "had_key": had_key}))
"""
# Prepares the real site: one note in the database, one public and one private file, the backup
# switch and, when a key is given, the backup key. RESTORE puts everything back.
KEY_HELPERS = Path(__file__).with_name("trial_key.py").read_text()
PREPARE = KEY_HELPERS + r"""
import json, os, sys
task = json.loads(sys.argv[1])
site = task["site"]
os.chdir("/home/frappe/frappe-bench/sites")
import frappe
frappe.init(site)
frappe.connect()
if task.get("key"):
    begin_trial(os.path.join(site, "site_config.json"), task["owner"], task["key"])
frappe.db.set_single_value("System Settings", "encrypt_backup", task["switch"])
note = frappe.get_doc({"doctype": "Note", "title": task["marks"]["database"], "content": task["marks"]["database"]})
note.insert(ignore_permissions=True)
frappe.db.commit()
frappe.clear_cache()
for part in ("public", "private"):
    with open(os.path.join(site, part, "files", task["file"]), "w") as stream:
        stream.write(task["marks"][part] + "\n")
"""
RESTORE = KEY_HELPERS + r"""
import json, os, sys
task = json.loads(sys.argv[1])
site = task["site"]
os.chdir("/home/frappe/frappe-bench/sites")
import frappe
frappe.init(site)
frappe.connect()
def restore_settings():
    frappe.db.set_single_value("System Settings", "encrypt_backup", task["before"]["switch"])
    for name in frappe.get_all("Note", filters={"title": task["marks"]["database"]}, pluck="name"):
        frappe.delete_doc("Note", name, force=True, ignore_permissions=True)
    frappe.db.commit()
    frappe.clear_cache()
if "owner" in task:
    finish_trial(os.path.join(site, "site_config.json"), task["owner"], restore_settings)
else:
    restore_settings()
for part in ("public", "private"):
    planted = os.path.join(site, part, "files", task["file"])
    if os.path.isfile(planted):
        os.remove(planted)
left = os.path.isdir("deploy-backups") and sorted(name for name in os.listdir("deploy-backups") if name.startswith("trial-"))
print("\n" + json.dumps({"left": left or []}))
"""

# Reads the backup key of each site before any backup is taken: Frappe writes a missing key at
# the first backup, so a later reading cannot tell who wrote it. It prints true or false for each
# site and never the key.
INSTALLED = r"""
import json, os, sys
os.chdir("/home/frappe/frappe-bench/sites")
usable = {}
for site in json.loads(sys.argv[1]):
    import frappe
    from platform_core.config import backup_encryption as policy
    frappe.init(site)
    try:
        frappe.connect()
        enabled = frappe.db.get_single_value("System Settings", "encrypt_backup")
        pending = os.path.lexists(os.path.join(site, "site_config.json.trial-key"))
        usable[site] = int(enabled or 0) == 1 and not pending and policy.own_key_state() == policy.USABLE
    finally:
        frappe.destroy()
print("\n" + json.dumps(usable))
"""

# What INSTALLED answered before any class of this file ran. The classes that prepare a site take
# a backup of every site, and that backup gives a site without a key its first key.
BEFORE_ANY_BACKUP = {}


def setUpModule():
    if LIVE:
        sites = parity.sites()
        results = last_line(parity.run_python("tenant-web", INSTALLED, json.dumps(sites)))
        if not sites or results != dict.fromkeys(sites, True):
            raise RuntimeError("Recover missing or unsafe backup keys before testing")
        BEFORE_ANY_BACKUP.update(results)


def last_line(output):
    return json.loads(output.strip().splitlines()[-1])


def new_key(first=None):
    """A key in the form Frappe writes: 32 random bytes in URL-safe base64, 44 characters."""
    while True:
        key = base64.urlsafe_b64encode(os.urandom(32)).decode()
        if first is None and key[0] != "-":
            return key
        if first is not None:
            return first + key[1:]


def trial(**options):
    return backup_encryption.run_trial(secret_files.Docker(parity.docker_command()), parity.PROJECT, **options)


def kinds(report):
    return sorted({finding["kind"] for finding in report["findings"]})


def state_of(site):
    return last_line(parity.run_python("tenant-web", STATE, json.dumps({"site": site})))


def restore(task):
    """Put the switch and the key of the site back as `task["before"]` says, and take out what was planted."""
    kept = {name: held for name, held in task.items() if name != "key"}
    parity.run_python("tenant-web", RESTORE, json.dumps(kept))


def prepare(task, undo_later):
    """Prepare the real site for `task`.

    The state of the site is read before anything is written, and the undoing is handed to
    `undo_later` at once. A preparation that fails half way is then undone to that state too.
    """
    if task.get("key"):
        task["owner"] = uuid.uuid4().hex
    task["before"] = state_of(task["site"])
    undo_later(restore, task)
    parity.run_python("tenant-web", PREPARE, json.dumps(task))


class PreparedSite(unittest.TestCase):
    """The real site with known text in it; everything goes back to its former state afterwards."""

    switch = 1
    key_first = None

    @classmethod
    def setUpClass(cls):
        cls.site = parity.sites()[0]
        mark = uuid.uuid4().hex
        cls.marks = {part: f"g49-{part}-{mark}" for part in PARTS}
        cls.key = new_key(cls.key_first)
        cls.task = {"site": cls.site, "switch": cls.switch, "marks": cls.marks, "key": cls.key,
                    "file": f"g49-trial-{mark}.txt"}
        prepare(cls.task, cls.addClassCleanup)
        cls.report = trial(marks=cls.marks)
        cls.text = "\n".join(backup_encryption.lines(cls.report))
        cls.checked = cls.report["sites"][cls.site]


@unittest.skipUnless(LIVE, "needs the open environment: deploy/parity/parity.py test")
class EncryptedBackupTest(PreparedSite):
    """Switch on and a usable key: the backup of the real site opens only with that key."""

    def test_trial_passes(self):
        self.assertEqual(self.report["findings"], [])
        self.assertTrue(self.text.endswith("PASS"), self.text)

    def test_switch_is_read_from_the_real_site(self):
        self.assertEqual(self.checked["switch"], 1)

    def test_backup_has_three_encrypted_parts(self):
        self.assertEqual(sorted(self.checked["parts"]), sorted(PARTS))
        for part, entry in self.checked["parts"].items():
            self.assertTrue(entry["encrypted"], part)
            self.assertIn("-enc.", entry["file"])
            self.assertGreater(entry["bytes"], 0)

    def test_known_text_of_the_site_is_not_readable_in_the_stored_files(self):
        for part, entry in self.checked["parts"].items():
            self.assertEqual(entry["plain"], [], part)

    def test_each_part_opens_with_the_key_of_the_site_and_holds_the_text_of_the_site(self):
        for part, entry in self.checked["parts"].items():
            self.assertTrue(entry["opened"], part)
            self.assertTrue(entry["form"], part)
            self.assertEqual(entry["marks"], [self.marks[part]], part)

    def test_each_part_refuses_a_new_key_and_the_key_with_one_changed_character(self):
        for part, entry in self.checked["parts"].items():
            self.assertEqual(
                entry["wrong"],
                [{"key": "a new key", "opened": False, "bytes": 0},
                 {"key": "the key with one changed character", "opened": False, "bytes": 0}], part)

    def test_key_is_a_fernet_key_in_the_closed_file_of_its_site(self):
        self.assertEqual(self.checked["key"], {
            "present": True, "valid": True, "dash": False, "mode": "0o600", "common": False, "shared": []})

    def test_no_file_beside_the_backup_holds_a_secret(self):
        """Frappe copies site_config.json, with the backup key, beside every backup it takes."""
        self.assertEqual(self.checked["others"], [])

    def test_trial_removes_the_files_it_made(self):
        self.assertFalse(self.report["left"])

    def test_report_names_the_key_but_never_holds_it(self):
        self.assertNotIn(self.key, json.dumps(self.report))
        self.assertNotIn(self.key, self.text)

    def test_backup_leaves_no_secret_outside_its_own_file(self):
        """G-49 uses the result of G-112: the backup key is a secret of the site like any other."""
        after = secret_files.run_trial(
            secret_files.Docker(parity.docker_command()), parity.PROJECT, parity.STATE)
        self.assertIn(f"{self.site}:backup_encryption_key", after["secrets"])
        self.assertEqual(after["findings"], [])


@unittest.skipUnless(LIVE, "needs the open environment: deploy/parity/parity.py test")
class SwitchOffTest(PreparedSite):
    """The trial must fail when the site stores its backup without encryption."""

    switch = 0

    def test_trial_fails_and_names_the_switch_and_every_plain_part(self):
        self.assertEqual(kinds(self.report), ["plain backup", "switch off"])
        plain = sorted(finding["what"].split()[0] for finding in self.report["findings"]
                       if finding["kind"] == "plain backup")
        self.assertEqual(plain, sorted(PARTS))
        self.assertTrue(self.text.endswith("FAIL"), self.text)

    def test_known_text_of_the_site_is_readable_in_the_plain_files(self):
        """The search for known text is not empty-handed: it finds the text when the file is plain."""
        for part in ("private", "public"):
            self.assertEqual(self.checked["parts"][part]["plain"], [self.marks[part]], part)

    def test_trial_removes_the_files_it_made(self):
        self.assertFalse(self.report["left"])


@unittest.skipUnless(LIVE, "needs the open environment: deploy/parity/parity.py test")
class DashKeyTest(PreparedSite):
    """A key that begins with "-" (AJA-6576): GnuPG reads it as an option and nothing is encrypted.

    Frappe gives the key to gpg as an argument. One key in 64 begins with "-". Frappe then keeps
    the plain file under its "-enc" name and says that the backup succeeded.
    """

    key_first = "-"

    def test_trial_fails_although_the_switch_is_on_and_the_file_names_say_encrypted(self):
        self.assertEqual(self.checked["switch"], 1)
        self.assertEqual(kinds(self.report), ["key begins with -", "plain backup"])
        for part, entry in self.checked["parts"].items():
            self.assertIn("-enc.", entry["file"], part)
            self.assertFalse(entry["encrypted"], part)
        self.assertTrue(self.text.endswith("FAIL"), self.text)
        self.assertNotIn(self.key, self.text)


@unittest.skipUnless(LIVE, "needs the open environment: deploy/parity/parity.py test")
class FailedPreparationTest(unittest.TestCase):
    """A preparation that stops half way is undone to the switch and the key that the site held."""

    def test_site_whose_switch_was_off_has_it_off_again_after_a_preparation_that_failed(self):
        site = parity.sites()[0]
        mark = uuid.uuid4().hex
        marks = {part: f"g49-{part}-{mark}" for part in PARTS}
        # No key is given, so neither preparation touches the backup key of the site.
        switch_off = {"site": site, "switch": 0, "marks": marks, "file": f"g49-trial-{mark}.txt"}
        prepare(switch_off, self.addCleanup)
        self.assertEqual(state_of(site)["switch"], 0)

        # The second preparation turns the switch on, and then it cannot write its file.
        failing = {**switch_off, "switch": 1, "file": f"g49-no-folder-{mark}/trial.txt"}
        # The state that the first preparation read is not handed on: this one reads its own.
        del failing["before"]
        undoing = []
        with self.assertRaises(parity.subprocess.CalledProcessError):
            prepare(failing, lambda *call: undoing.append(call))
        self.assertEqual(state_of(site)["switch"], 1)
        self.assertEqual(failing["before"], {"switch": 0, "had_key": switch_off["before"]["had_key"]})

        (undo, task), = undoing
        undo(task)
        self.assertEqual(state_of(site), failing["before"])


@unittest.skipUnless(LIVE, "needs the open environment: deploy/parity/parity.py test")
class InstalledSiteTest(unittest.TestCase):
    """The real site as its installation or last migration left it. This class prepares nothing.

    platform_core writes the backup key and turns the switch on (config/backup_encryption.py).
    A site that was installed before that step existed needs one "bench migrate" first.
    """

    @classmethod
    def setUpClass(cls):
        cls.site = parity.sites()[0]
        cls.usable = dict(BEFORE_ANY_BACKUP)
        without = sorted(site for site, has_key in cls.usable.items() if not has_key)
        if without:
            # No backup is taken here: the backup itself would give these sites a key.
            names = ", ".join(without)
            raise AssertionError(f"no usable backup key before the first backup of this file: {names}")
        cls.report = trial()
        cls.checked = cls.report["sites"][cls.site]

    def test_every_site_holds_a_usable_key_before_a_backup_is_taken(self):
        self.assertEqual(self.usable, {site: True for site in parity.sites()})

    def test_trial_passes_with_no_preparation(self):
        self.assertEqual(self.report["findings"], [])
        record = "\n".join(backup_encryption.lines(self.report))
        self.assertTrue(record.endswith("PASS"), record)

    def test_switch_is_on(self):
        self.assertEqual(self.checked["switch"], 1)

    def test_backup_has_three_encrypted_parts(self):
        self.assertEqual(sorted(self.checked["parts"]), sorted(PARTS))
        for part, entry in self.checked["parts"].items():
            with self.subTest(part=part):
                self.assertTrue(entry["encrypted"], entry["file"])
                self.assertTrue(entry["opened"], entry["file"])
                self.assertTrue(entry["form"], entry["file"])

    def test_trial_removes_the_files_it_made(self):
        self.assertFalse(self.report["left"])


@unittest.skipUnless(LIVE, "needs the open environment: deploy/parity/parity.py test")
class RestoredSiteTest(unittest.TestCase):
    """The classes above leave the site as they found it."""

    def test_no_trial_folder_and_no_planted_file_is_left(self):
        code = ("import glob,json;print(json.dumps(glob.glob('/home/frappe/frappe-bench/sites/deploy-backups/trial-*')"
                "+glob.glob('/home/frappe/frappe-bench/sites/*/*/files/g49-trial-*')"
                "+glob.glob('/home/frappe/frappe-bench/sites/*/site_config.json.trial-key')))")
        self.assertEqual(json.loads(parity.run_python("tenant-web", code)), [])


if __name__ == "__main__":
    unittest.main()
