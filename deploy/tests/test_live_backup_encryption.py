"""File checks for the live trial of G-49 (deploy/live/backup_encryption.py, AJA-6576).

These tests need no container. The trial itself runs against the open live-like environment in
deploy/parity/tests/test_backup_encryption.py.
"""

import base64
import gzip
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(DEPLOY / "live"))

import backup_encryption  # noqa: E402
import secret_files  # noqa: E402

SITE = "demo.test"
# A second secret of the made-up site. The text is joined here so that no scanner reads it as a real key.
MADE_UP = "-".join(("uydurma", "deneme", "degeri", "0123456789"))
MARKS = {"database": "known-text-of-the-database", "private": "known-text-of-a-private-file",
         "public": "known-text-of-a-public-file"}
NAMES = {"database": "20261208_120000-demo_test-database{enc}.sql.gz",
         "private": "20261208_120000-demo_test-private-files{enc}.tar",
         "public": "20261208_120000-demo_test-files{enc}.tar"}


def made_up_key(first="k"):
    return first + base64.urlsafe_b64encode(os.urandom(32)).decode()[1:]


def plain_part(part):
    """The bytes Frappe stores for a part before it encrypts them."""
    if part == "database":
        # Frappe writes the dump as several gzip members; the text of the site is not in the first.
        return (gzip.compress(b"-- MariaDB dump\n") + gzip.compress(b"CREATE TABLE `tabNote` (x int);\n")
                + gzip.compress(f"-- row of tabNote: {MARKS[part]}\n".encode()))
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        text = (MARKS[part] + "\n").encode()
        entry = tarfile.TarInfo(f"./{SITE}/{part}/files/note.txt")
        entry.size = len(text)
        archive.addfile(entry, io.BytesIO(text))
    return stream.getvalue()


@unittest.skipUnless(shutil.which("gpg"), "needs the gpg program")
class VerifyProbeTest(unittest.TestCase):
    """The reading step of the trial on a made-up bench with real gpg messages."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sites = Path(os.path.realpath(folder.name)) / "sites"
        (self.sites / SITE).mkdir(parents=True)
        self.root = self.sites / "deploy-backups" / "trial-0123"
        self.backup = self.root / SITE
        self.backup.mkdir(parents=True)
        self.key = made_up_key()
        self.write_config({"backup_encryption_key": self.key, "kimlik_deletion_hmac_key": MADE_UP})

    def write_config(self, held, mode=0o600, site=SITE):
        (self.sites / site).mkdir(exist_ok=True)
        config = self.sites / site / "site_config.json"
        config.write_text(json.dumps(held), encoding="utf-8")
        config.chmod(mode)

    def store(self, part, key=None, enc="-enc"):
        """Write one part the way Frappe does: "gpg -c" with the key, or plain when key is None."""
        path = self.backup / NAMES[part].format(enc=enc)
        path.write_bytes(plain_part(part))
        if key is not None:
            with tempfile.TemporaryDirectory() as home:
                # Without gpg-agent, gpg 2.4 writes the whole message and then ends with 2, so the
                # exit code is not checked here. The tenant image has no agent, and Frappe does not
                # read the code either.
                finished = subprocess.run(
                    ["gpg", "--no-options", "--no-autostart", "--no-symkey-cache", "--homedir", home, "--batch", "--yes",
                     "--pinentry-mode", "loopback", "--passphrase-fd", "0", "--output", str(path) + ".gpg",
                     "--symmetric", str(path)],
                    input=key.encode() + b"\n", check=False, capture_output=True)
            self.assertTrue(os.path.isfile(str(path) + ".gpg"), finished.stderr)
            os.replace(str(path) + ".gpg", path)
        return path

    def probe(self, marks=None, remove=None, folders=None):
        task = {"name_rule": secret_files.NAME_RULE, "shortest": secret_files.SHORTEST,
                "folders": folders or {SITE: str(self.backup)}, "marks": MARKS if marks is None else marks,
                "remove": str(remove or self.root), "trial_folder": backup_encryption.TRIAL_FOLDER}
        finished = subprocess.run(
            [sys.executable, "-I", "-c", backup_encryption.VERIFY_PROBE], input=json.dumps(task),
            capture_output=True, text=True, check=True, env={**os.environ, "ATONOTA_SITES_PATH": str(self.sites)})
        return json.loads(finished.stdout.strip().splitlines()[-1])

    def report(self, verified, switch=1):
        """The report run_trial builds from the two probes."""
        report = {"project": "made-up", "gpg": True, "marks": MARKS, "left": verified["left"], "sites": {
            site: {"switch": switch, "key_before": True, "backup": "finished", **entry}
            for site, entry in verified["sites"].items()}}
        report["findings"] = backup_encryption.findings_of(report)
        return report

    def kinds(self, report):
        return sorted({finding["kind"] for finding in report["findings"]})

    def test_encrypted_backup_opens_with_its_key_and_refuses_two_wrong_keys(self):
        for part in backup_encryption.PARTS:
            self.store(part, self.key)
        verified = self.probe()
        checked = verified["sites"][SITE]
        for part in backup_encryption.PARTS:
            entry = checked["parts"][part]
            self.assertEqual((entry["encrypted"], entry["opened"], entry["form"]), (True, True, True), part)
            self.assertEqual(entry["plain"], [], part)
            self.assertEqual(entry["marks"], [MARKS[part]], part)
            self.assertEqual([(tried["opened"], tried["bytes"]) for tried in entry["wrong"]], [(False, 0)] * 2, part)
        self.assertEqual(checked["key"], {
            "present": True, "valid": True, "dash": False, "mode": "0o600", "common": False, "shared": []})
        report = self.report(verified)
        self.assertEqual(report["findings"], [])
        text = "\n".join(backup_encryption.lines(report))
        self.assertTrue(text.endswith("findings: 0\nPASS"), text)
        self.assertNotIn(self.key, json.dumps(verified) + text)

    def test_plain_file_under_an_encrypted_name_is_found(self):
        """Frappe keeps the plain file under its "-enc" name when gpg fails."""
        self.store("database", self.key)
        self.store("private", self.key)
        self.store("public", None)
        verified = self.probe()
        entry = verified["sites"][SITE]["parts"]["public"]
        self.assertEqual((entry["encrypted"], entry["opened"], entry["plain"]), (False, False, [MARKS["public"]]))
        report = self.report(verified)
        self.assertEqual([(finding["kind"], finding["what"].split()[0]) for finding in report["findings"]],
                         [("plain backup", "public")])
        self.assertTrue("\n".join(backup_encryption.lines(report)).endswith("findings: 1\nFAIL"))

    def test_part_that_another_key_encrypted_does_not_open(self):
        for part in backup_encryption.PARTS:
            self.store(part, self.key if part != "database" else made_up_key())
        report = self.report(self.probe())
        self.assertEqual([(finding["kind"], finding["what"].split()[0]) for finding in report["findings"]],
                         [("not opened", "database")])

    def test_missing_part_and_switch_off_are_findings(self):
        self.store("database", self.key)
        self.store("public", self.key)
        self.assertEqual(self.kinds(self.report(self.probe(), switch=0)), ["missing part", "switch off"])

    def test_opened_part_without_the_known_text_is_a_finding(self):
        for part in backup_encryption.PARTS:
            self.store(part, self.key)
        verified = self.probe(marks={**MARKS, "private": "text-that-is-not-in-the-backup"})
        report = {"project": "made-up", "gpg": True, "marks": {**MARKS, "private": "text-that-is-not-in-the-backup"},
                  "left": False, "sites": {SITE: {"switch": 1, "key_before": True, "backup": "finished",
                                                  **verified["sites"][SITE]}}}
        self.assertEqual([(finding["kind"], finding["what"].split()[0]) for finding in backup_encryption.findings_of(report)],
                         [("wrong content", "private")])

    def test_copy_of_the_site_file_beside_the_backup_is_found(self):
        """Frappe writes site_config.json, with the backup key, beside the backup."""
        for part in backup_encryption.PARTS:
            self.store(part, self.key)
        copy = self.backup / "20261208_120000-demo_test-site_config_backup-enc.json"
        copy.write_text((self.sites / SITE / "site_config.json").read_text(encoding="utf-8"), encoding="utf-8")
        copy.chmod(0o644)
        verified = self.probe()
        self.assertEqual(verified["sites"][SITE]["others"], [
            {"file": copy.name, "mode": "0o644", "holds": ["backup_encryption_key", "kimlik_deletion_hmac_key"]}])
        report = self.report(verified)
        self.assertEqual(self.kinds(report), ["secret beside the backup"])
        self.assertNotIn(self.key, "\n".join(backup_encryption.lines(report)))

    def test_key_rules(self):
        """Each state of the key that keeps a backup from being safe is named."""
        for part in backup_encryption.PARTS:
            self.store(part, self.key)
        cases = [
            ({"backup_encryption_key": self.key}, 0o644, ["open key file"]),
            ({"backup_encryption_key": "too-short"}, 0o600, ["malformed key", "not opened"]),
            ({"kimlik_deletion_hmac_key": MADE_UP}, 0o600, ["no key", "not opened"]),
        ]
        for held, mode, expected in cases:
            self.write_config(held, mode)
            # The folder stays for the next case: the probe removes only the folder it is told to.
            self.assertEqual(self.kinds(self.report(self.probe(remove=self.sites / "nowhere"))), expected, sorted(held))

    def test_key_that_begins_with_a_dash_is_a_finding(self):
        """gpg reads such a key as an option when Frappe passes it as an argument (AJA-6576)."""
        dash = made_up_key("-")
        self.write_config({"backup_encryption_key": dash})
        for part in backup_encryption.PARTS:
            self.store(part, None)
        report = self.report(self.probe())
        self.assertEqual(self.kinds(report), ["key begins with -", "plain backup"])

    def test_key_in_the_common_file_and_a_key_of_two_sites_are_findings(self):
        for part in backup_encryption.PARTS:
            self.store(part, self.key)
        (self.sites / "common_site_config.json").write_text(json.dumps({"backup_encryption_key": self.key}))
        self.write_config({"backup_encryption_key": self.key}, site="other.test")
        other = self.root / "other.test"
        other.mkdir()
        verified = self.probe(folders={SITE: str(self.backup), "other.test": str(other)})
        self.assertEqual(verified["sites"][SITE]["key"]["shared"], ["other.test"])
        self.assertTrue(verified["sites"][SITE]["key"]["common"])
        report = self.report(verified)
        self.assertLessEqual({"key in common file", "shared key", "missing part"}, set(self.kinds(report)))

    def test_only_the_folder_of_the_trial_is_removed(self):
        for part in backup_encryption.PARTS:
            self.store(part, self.key)
        kept = self.sites / "deploy-backups" / "20261208T120000Z"
        kept.mkdir()
        self.assertTrue(self.probe(remove=kept)["left"])
        self.assertTrue(kept.is_dir())
        self.assertTrue(self.root.is_dir())
        self.assertFalse(self.probe()["left"])
        self.assertFalse(self.root.exists())
        self.assertTrue(kept.is_dir())


class BackupCommandTest(unittest.TestCase):
    def test_trial_takes_the_backup_with_the_options_of_the_deployment(self):
        """remote/backup and the trial must take the same backup, or the trial proves nothing."""
        text = (DEPLOY / "remote/backup").read_text(encoding="utf-8")
        options = " ".join(backup_encryption.BACKUP_OPTIONS)
        self.assertIn(f'bench --site "$site" backup {options} --backup-path "$inside"', text)
        self.assertEqual(backup_encryption.backup_command("a.test", "/folder"),
                         ["bench", "--site", "a.test", "backup", *backup_encryption.BACKUP_OPTIONS,
                          "--backup-path", "/folder"])

    def test_backup_holds_no_copy_of_the_site_file(self):
        """The copy holds the backup key and every other secret of the site in plain text."""
        options = backup_encryption.BACKUP_OPTIONS
        self.assertEqual(options[options.index("--backup-path-conf") + 1], "/dev/null")

    def test_trial_folder_lies_beside_the_backup_folders_of_the_deployment(self):
        text = (DEPLOY / "remote/backup").read_text(encoding="utf-8")
        self.assertIn("/home/frappe/frappe-bench/sites/deploy-backups/", text)
        self.assertTrue(backup_encryption.TRIAL_FOLDER.startswith("deploy-backups/trial-"))


class FindingsTest(unittest.TestCase):
    """findings_of on reports that need no gpg."""

    def report(self, **changes):
        part = {"file": "x", "bytes": 9, "encrypted": True, "plain": [], "opened": True, "form": True, "marks": [],
                "wrong": [{"key": "a new key", "opened": False, "bytes": 0},
                          {"key": "the key with one changed character", "opened": False, "bytes": 0}]}
        site = {"switch": 1, "key_before": True, "backup": "finished", "others": [],
                "key": {"present": True, "valid": True, "dash": False, "mode": "0o600", "common": False, "shared": []},
                "parts": {name: json.loads(json.dumps(part)) for name in backup_encryption.PARTS}}
        report = {"project": "made-up", "gpg": True, "marks": {}, "left": False, "sites": {SITE: site}}
        for path, setting in changes.items():
            target, names = report, path.split("__")
            for name in names[:-1]:
                target = target[SITE] if name == "site" else target[name]
            target[names[-1]] = setting
        return report

    def kinds(self, **changes):
        return [finding["kind"] for finding in backup_encryption.findings_of(self.report(**changes))]

    def test_sound_report_has_no_finding(self):
        self.assertEqual(self.kinds(), [])

    def test_each_failed_step_is_a_finding(self):
        wrong = [{"key": "a new key", "opened": False, "bytes": 512},
                 {"key": "the key with one changed character", "opened": False, "bytes": 0}]
        for changes, expected in (
            ({"gpg": False}, ["no gpg"]),
            ({"left": True}, ["files left"]),
            ({"sites__site__backup": "failed"}, ["backup failed"]),
            ({"sites__site__parts__public__wrong": wrong}, ["opened with a wrong key"]),
            ({"sites__site__parts__public__wrong": []}, ["not opened"]),
            ({"sites__site__parts__database__form": False}, ["wrong content"]),
            ({"sites__site__parts__private__plain": ["known"]}, ["plain text"]),
        ):
            self.assertEqual(self.kinds(**changes), expected, changes)


class ParityCommandTest(unittest.TestCase):
    def test_parity_runs_the_trial_without_the_secret_folder(self):
        """The trial reads no env file; the key never leaves the container."""
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import parity; "
                "print(parity.TRIALS['backup-encryption'])")
        script = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(DEPLOY / "parity")],
                                capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(script, "backup_encryption.py")
        self.assertTrue(os.access(DEPLOY / "live" / script, os.X_OK))
        finished = subprocess.run([sys.executable, "-I", "-B", str(DEPLOY / "live" / script), "--help"],
                                  capture_output=True, text=True, check=True)
        self.assertNotIn("--secret-folder", finished.stdout)


if __name__ == "__main__":
    unittest.main()
