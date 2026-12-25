# SPDX-License-Identifier: MIT
"""CC-P177: the restore drill opens an encrypted backup with the backup key of the site.

The tests run the drill from its command line (deploy/restore_drill.py main), as a person does.
A fake bench stands in for the containers. It encrypts each backup with the key that the site
holds at that moment, and its gpg opens a part only with that key. The keys are test values.

CC-P177-A: an encrypted backup is restored into an empty trial site. The marker note and its
           attachment are read there.
CC-P177-B: after the key of the site changed, an old backup opens with its old key. The key
           version comes from the backup record.
CC-P177-C: a wrong key stops the drill with a clear error before any trial site is created.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_restore_drill import DRILL, DRILL_ID, NOW, SOURCE, FakeBench, restore_drill  # noqa: E402

# Test-only stand-ins for backup keys. They are built here, so no key text sits in the source.
OLD_KEY = "-".join(("old", "trial", "only"))
NEW_KEY = "-".join(("new", "trial", "only"))
FOLDER = f"{restore_drill.DRILL_ROOT}/{DRILL_ID}"
ENCRYPTED_NAMES = [
    "20261226_090000-tenant1_localhost-database-enc.sql.gz",
    "20261226_090000-tenant1_localhost-files-enc.tar",
    "20261226_090000-tenant1_localhost-private-files-enc.tar",
]


class EncryptingBench(FakeBench):
    """A fake bench whose backups are encrypted with the key of the site at backup time."""

    def __init__(self, site_key, **options):
        super().__init__(files=list(ENCRYPTED_NAMES), **options)
        self.site_key = site_key
        self.keys = {}
        self.opened = {}
        self.stored = {}
        self.stdin_calls = []
        self.literal_packet = False

    def __call__(self, argv, stdin=None):
        if stdin is not None:
            self.stdin_calls.append((list(argv), stdin))
        if argv[:2] == ["sh", "-c"] and argv[2] == restore_drill.OPEN_PART:
            self.calls.append(list(argv))
            source, target = argv[4], argv[5]
            folder = source.rsplit("/", 1)[0]
            if folder not in self.backups or source.rsplit("/", 1)[1] not in self.files:
                raise restore_drill.DrillError(f"gpg: can't open '{source}'")
            # gpg reads the key from its standard input, never from an argument.
            if stdin is None or stdin.rstrip("\n") != self.keys[folder]:
                raise restore_drill.DrillError(
                    f"exited with 2: gpg: decryption failed: Bad session key {stdin!r}"
                )
            self.opened[target] = folder
            if self.literal_packet:
                # A plain OpenPGP literal packet: gpg exits with 0 but confirms no decryption.
                return "[GNUPG:] PLAINTEXT 62 0\n"
            return "[GNUPG:] BEGIN_DECRYPTION\n[GNUPG:] DECRYPTION_OKAY\n[GNUPG:] GOODMDC\n[GNUPG:] END_DECRYPTION\n"
        if argv[:2] == ["sh", "-c"] and argv[2] == restore_drill.WRITE_FILE:
            self.calls.append(list(argv))
            self.stored[argv[4]] = stdin
            return ""
        if argv[:2] == ["sh", "-c"] and argv[2] == restore_drill.READ_FILE:
            self.calls.append(list(argv))
            if argv[4] not in self.stored:
                raise restore_drill.DrillError(f"cat: {argv[4]}: No such file")
            return self.stored[argv[4]]
        if argv[:2] == ["sh", "-c"] and " restore " in argv[2]:
            paths = argv[5:8]
            if any("-enc" in path for path in paths):
                raise restore_drill.DrillError("Encryption key is required to decrypt the backup file.")
            folders = {self.opened[path] for path in paths}
            if len(folders) != 1:
                raise AssertionError(f"parts of different backups: {paths}")
            # The plain parts are restored from the opened copies of one backup.
            database = f"{folders.pop()}/{ENCRYPTED_NAMES[0]}"
            return super().__call__([*argv[:5], database, *argv[6:]])
        if argv[:1] == ["bench"] and "backup" in argv:
            answer = super().__call__(argv)
            self.keys[argv[argv.index("--backup-path") + 1]] = self.site_key
            return answer
        if argv[:2] == ["rm", "-rf"] and argv[3].endswith(".open"):
            self.calls.append(list(argv))
            self.opened = {path: folder for path, folder in self.opened.items() if not path.startswith(argv[3])}
            return ""
        return super().__call__(argv)


def write_keyring(folder, current, keys):
    path = Path(folder) / "keyring.json"
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump({"current": current, "keys": keys}, stream)
    return path


def drill_cli(bench, *arguments):
    """Run the drill from its command line. Return the exit code, the report and the printed text."""
    with tempfile.TemporaryDirectory() as trial:
        result_path = Path(trial) / "result.json"
        out, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(errors):
            code = restore_drill.main(
                ["--site", SOURCE, "--result", str(result_path), *arguments],
                runner=bench, now=lambda: NOW, token=DRILL_ID,
            )
        report = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else None
        return code, report, out.getvalue() + errors.getvalue()


class TrialFolder:
    """A trial folder outside the checkout. Only it holds the keyring file."""

    def __enter__(self):
        self._folder = tempfile.TemporaryDirectory()
        return Path(self._folder.name)

    def __exit__(self, *exc):
        self._folder.cleanup()


class CcP177EncryptedRestoreTests(unittest.TestCase):
    def assert_no_key_leaks(self, bench, *texts):
        for key in (OLD_KEY, NEW_KEY):
            for text in texts:
                self.assertNotIn(key, text)
            for argv in bench.calls:
                self.assertNotIn(key, " ".join(argv))
            for path, content in bench.stored.items():
                self.assertNotIn(key, content, path)

    def test_cc_p177_a_encrypted_backup_restores_into_an_empty_site(self):
        bench = EncryptingBench(OLD_KEY)
        with TrialFolder() as trial:
            keyring = write_keyring(trial, "k1", {"k1": OLD_KEY})
            code, report, printed = drill_cli(bench, "--keyring", str(keyring))

        self.assertEqual(code, 0, printed)
        self.assertEqual(report["status"], "pass", report["error"])
        self.assertEqual(restore_drill.evaluate(report), [])
        self.assertEqual(report["checks"]["target"]["empty"], True)
        self.assertEqual(report["checks"]["encryption"],
                         {"encrypted": True, "key_version": "k1", "opened": ["database", "public", "private"]})
        # The sample record and its attachment are read on the restored site.
        self.assertTrue(report["checks"]["marker_restored"])
        attachment = report["checks"]["attachment"]
        self.assertTrue(attachment["restored"])
        self.assertTrue(attachment["matches"])
        self.assertEqual(attachment["restored_sha256"], attachment["source_sha256"])
        # Every part was opened with the key on stdin, then the plain copies were restored.
        opened = [argv for argv, _ in bench.stdin_calls if argv[2] == restore_drill.OPEN_PART]
        self.assertEqual(len(opened), 3)
        self.assertTrue(all(stdin == OLD_KEY + "\n" for argv, stdin in bench.stdin_calls
                            if argv[2] == restore_drill.OPEN_PART))
        self.assertNotIn(DRILL, bench.sites)
        self.assertEqual(bench.backups, {})
        self.assertEqual(bench.opened, {})
        self.assertTrue(all(report["cleanup"].values()))
        # Frappe would copy site_config.json, with the key, beside the backup. The drill stops it.
        backup = next(argv for argv in bench.calls if argv[:1] == ["bench"] and "backup" in argv)
        self.assertEqual(backup[backup.index("--backup-path-conf") + 1], "/dev/null")
        self.assert_no_key_leaks(bench, json.dumps(report), printed)

    def test_cc_p177_b_old_backup_opens_with_old_key_after_the_key_changed(self):
        bench = EncryptingBench(OLD_KEY)
        with TrialFolder() as trial:
            old_ring = write_keyring(trial, "k1", {"k1": OLD_KEY})
            code, first, printed = drill_cli(bench, "--keyring", str(old_ring), "--keep-backup")
            self.assertEqual(code, 0, printed)
            self.assertEqual(first["kept_backup"], FOLDER)
            # The backup record names the key version, never the key.
            record = json.loads(bench.stored[f"{FOLDER}/{restore_drill.BACKUP_RECORD}"])
            self.assertEqual(record["key_version"], "k1")
            self.assertTrue(record["encrypted"])

            # The key of the site changes. The keyring keeps the old key beside the new one.
            bench.site_key = NEW_KEY
            old_ring.unlink()
            rotated = write_keyring(trial, "k2", {"k1": OLD_KEY, "k2": NEW_KEY})
            code, report, printed = drill_cli(bench, "--keyring", str(rotated), "--from-backup", FOLDER)

        self.assertEqual(code, 0, printed)
        self.assertEqual(report["status"], "pass", report["error"])
        self.assertEqual(report["kind"], "restore-drill-from-backup")
        self.assertEqual(report["checks"]["encryption"]["key_version"], "k1")
        self.assertEqual(report["checks"]["encryption"]["opened"], ["database", "public", "private"])
        self.assertTrue(report["checks"]["marker_restored"])
        self.assertTrue(report["checks"]["attachment"]["matches"])
        self.assertEqual(restore_drill.evaluate(report), [])
        opened_with = {stdin for argv, stdin in bench.stdin_calls[-3:]}
        self.assertEqual(opened_with, {OLD_KEY + "\n"})
        # The restored backup is removed afterwards, and the trial site is dropped.
        self.assertNotIn(FOLDER, bench.backups)
        self.assertNotIn(DRILL, bench.sites)
        self.assertEqual(bench.opened, {})
        self.assert_no_key_leaks(bench, json.dumps(first), json.dumps(report), printed)

    def test_cc_p177_b_old_backup_without_its_old_key_stops_clearly(self):
        bench = EncryptingBench(OLD_KEY)
        with TrialFolder() as trial:
            old_ring = write_keyring(trial, "k1", {"k1": OLD_KEY})
            drill_cli(bench, "--keyring", str(old_ring), "--keep-backup")
            bench.site_key = NEW_KEY
            old_ring.unlink()
            current_only_ring = write_keyring(trial, "k2", {"k2": NEW_KEY})
            code, report, printed = drill_cli(bench, "--keyring", str(current_only_ring), "--from-backup", FOLDER)

        self.assertEqual(code, 1)
        self.assertIn("The keyring has no key of version k1", report["error"])
        # A backup that did not restore stays for the next try with the old key.
        self.assertIn(FOLDER, bench.backups)
        self.assertNotIn(DRILL, bench.sites)
        self.assert_no_key_leaks(bench, json.dumps(report), printed)

    def test_cc_p177_c_wrong_key_stops_with_a_clear_error(self):
        bench = EncryptingBench(OLD_KEY)
        with TrialFolder() as trial:
            keyring = write_keyring(trial, "k2", {"k2": NEW_KEY})
            code, report, printed = drill_cli(bench, "--keyring", str(keyring))

        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "fail")
        self.assertEqual(
            report["error"],
            "The database part does not open with key version k2. The key is wrong or the part is damaged",
        )
        self.assertIn("does not open with key version k2", printed)
        # The drill stops before it creates the trial site or restores anything.
        self.assertFalse(any(argv[0] == "sh" and ("bench new-site" in argv[2] or " restore " in argv[2])
                             for argv in bench.calls))
        self.assertFalse(report["recovery"]["integrity_verified"])
        self.assertEqual(report["checks"]["encryption"]["opened"], [])
        self.assertTrue(all(report["cleanup"].values()))
        self.assertEqual(bench.backups, {})
        self.assertEqual(bench.sites[SOURCE]["Note"], {"n-old"})
        # The gpg message carried the key; the drill does not repeat it.
        self.assert_no_key_leaks(bench, json.dumps(report), printed)

    def test_plain_packet_under_an_encrypted_name_is_refused(self):
        bench = EncryptingBench(OLD_KEY)
        bench.literal_packet = True
        with TrialFolder() as trial:
            keyring = write_keyring(trial, "k1", {"k1": OLD_KEY})
            code, report, _ = drill_cli(bench, "--keyring", str(keyring))
        self.assertEqual(code, 1)
        self.assertIn("The database part is not a backup encrypted with a key", report["error"])
        self.assertFalse(any(argv[0] == "sh" and "bench new-site" in argv[2] for argv in bench.calls))

    def test_kept_backup_stays_when_its_restore_checks_fail(self):
        bench = EncryptingBench(OLD_KEY)
        with TrialFolder() as trial:
            keyring = write_keyring(trial, "k1", {"k1": OLD_KEY})
            drill_cli(bench, "--keyring", str(keyring), "--keep-backup")
            bench.lose_marker = True
            code, report, _ = drill_cli(bench, "--keyring", str(keyring), "--from-backup", FOLDER)
        self.assertEqual(code, 1)
        self.assertFalse(report["checks"]["marker_restored"])
        self.assertEqual(report["kept_backup"], FOLDER)
        self.assertIn(FOLDER, bench.backups)
        self.assertNotIn(DRILL, bench.sites)

    def test_record_that_names_fewer_parts_is_refused(self):
        bench = EncryptingBench(OLD_KEY)
        with TrialFolder() as trial:
            keyring = write_keyring(trial, "k1", {"k1": OLD_KEY})
            drill_cli(bench, "--keyring", str(keyring), "--keep-backup")
            path = f"{FOLDER}/{restore_drill.BACKUP_RECORD}"
            record = json.loads(bench.stored[path])
            del record["parts"]["public"]
            bench.stored[path] = json.dumps(record)
            code, report, _ = drill_cli(bench, "--keyring", str(keyring), "--from-backup", FOLDER)
        self.assertEqual(code, 1)
        self.assertEqual(report["error"], "The backup record does not name the three parts")

    def test_plain_backup_with_a_keyring_is_refused(self):
        bench = FakeBench()
        with TrialFolder() as trial:
            keyring = write_keyring(trial, "k1", {"k1": OLD_KEY})
            code, report, printed = drill_cli(bench, "--keyring", str(keyring))
        self.assertEqual(code, 1)
        self.assertIn("these parts are not encrypted: database, public, private", report["error"])

    def test_encrypted_backup_without_a_keyring_names_the_option(self):
        code, report, printed = drill_cli(EncryptingBench(OLD_KEY))
        self.assertEqual(code, 1)
        self.assertIn("marked as encrypted: database, private, public.", report["error"])
        self.assertIn("--keyring", report["error"])


class CcP177KeyringTests(unittest.TestCase):
    def test_keyring_inside_the_checkout_is_refused(self):
        inside = restore_drill.REPOSITORY / "deploy" / "keyring.json"
        with self.assertRaisesRegex(restore_drill.DrillError, "outside this checkout"):
            restore_drill.Keyring.load(inside)

    def test_keyring_others_can_read_is_refused(self):
        with TrialFolder() as trial:
            path = write_keyring(trial, "k1", {"k1": OLD_KEY})
            path.chmod(0o644)
            with self.assertRaisesRegex(restore_drill.DrillError, "0600"):
                restore_drill.Keyring.load(path)

    def test_keyring_rejects_a_key_that_gpg_would_take_as_an_option(self):
        with self.assertRaisesRegex(restore_drill.DrillError, "begins with '-'"):
            restore_drill.Keyring({"k1": "-" + OLD_KEY}, "k1")
        with self.assertRaisesRegex(restore_drill.DrillError, "current key version"):
            restore_drill.Keyring({"k1": OLD_KEY}, "k9")
        with self.assertRaisesRegex(restore_drill.DrillError, "current key version"):
            restore_drill.Keyring({"k1": OLD_KEY}, ["k1"])

    def test_keyring_text_shows_versions_only(self):
        keyring = restore_drill.Keyring({"k1": OLD_KEY, "k2": NEW_KEY}, "k2")
        self.assertNotIn(OLD_KEY, repr(keyring))
        self.assertNotIn(NEW_KEY, repr(keyring))
        self.assertEqual(keyring.versions, ["k1", "k2"])

    def test_compose_runner_passes_the_key_by_variable_name_only(self):
        seen = {}

        def run_container(command, **options):
            seen["command"] = list(command)
            seen["value"] = os.environ.get(restore_drill.STDIN_VARIABLE)
            seen["options"] = options
            printed = "Linking fresh assets to volume...\n" + restore_drill.OUTPUT_START + "\n[GNUPG:] GOODMDC\n"
            return restore_drill.subprocess.CompletedProcess(command, 0, printed, "")

        with patch.object(restore_drill.subprocess, "run", side_effect=run_container):
            output = restore_drill.compose_runner(["sh", "-c", restore_drill.OPEN_PART], stdin=OLD_KEY + "\n")
        self.assertEqual(output, "[GNUPG:] GOODMDC\n")
        # docker compose takes the value from its own environment; the argument holds the name only.
        self.assertIn(["-e", restore_drill.STDIN_VARIABLE],
                      [seen["command"][i:i + 2] for i in range(len(seen["command"]))])
        self.assertIn(restore_drill.START_THEN_FEED, seen["command"])
        self.assertNotIn(OLD_KEY, " ".join(seen["command"]))
        self.assertNotIn("input", seen["options"])
        self.assertEqual(seen["value"], OLD_KEY + "\n")
        # The value lives in the environment only during the one call.
        self.assertNotIn(restore_drill.STDIN_VARIABLE, os.environ)

    def test_compose_runner_without_stdin_keeps_the_plain_command(self):
        seen = {}

        def run_container(command, **options):
            seen["command"] = list(command)
            printed = restore_drill.OUTPUT_START + "\n"
            return restore_drill.subprocess.CompletedProcess(command, 0, printed, "")

        with patch.object(restore_drill.subprocess, "run", side_effect=run_container):
            restore_drill.compose_runner(["true"])
        self.assertNotIn("-e", seen["command"])
        self.assertIn(restore_drill.START_THEN_RUN, seen["command"])

    def test_from_backup_accepts_only_a_drill_folder(self):
        drill = restore_drill.RestoreDrill(runner=FakeBench(), clock=lambda: NOW)
        with self.assertRaisesRegex(restore_drill.DrillError, "kept drill backup"):
            drill.restore_kept_folder("/home/frappe/frappe-bench/sites/tenant1.localhost")

    def test_report_without_the_encryption_check_fails(self):
        bench = EncryptingBench(OLD_KEY)
        with TrialFolder() as trial:
            keyring = write_keyring(trial, "k1", {"k1": OLD_KEY})
            _, report, _ = drill_cli(bench, "--keyring", str(keyring))
        report["checks"]["encryption"]["opened"] = ["database"]
        self.assertIn("the encrypted parts did not all open with key version k1",
                      "\n".join(restore_drill.evaluate(report)))


class CcP177EvidenceTests(unittest.TestCase):
    """The local trial of 26 December 2026 (docs/evidence/cc-p177-encrypted-restore-drill.json)."""

    def setUp(self):
        path = restore_drill.REPOSITORY / "docs" / "evidence" / "cc-p177-encrypted-restore-drill.json"
        self.evidence = json.loads(path.read_text(encoding="utf-8"))

    def test_old_key_opened_the_backup_taken_before_the_key_change(self):
        first = self.evidence["CC-P177-A"]
        later = self.evidence["CC-P177-B"]["report"]
        for report in (first, later):
            self.assertEqual(report["stack"], "local")
            self.assertEqual(restore_drill.evaluate(report), [])
            self.assertEqual(report["status"], "pass")
            self.assertTrue(report["checks"]["encryption"]["encrypted"])
        self.assertEqual(later["kind"], "restore-drill-from-backup")
        self.assertEqual(later["backup"], first["kept_backup"])
        # The old backup opened with the version it was taken with, not the current one.
        self.assertEqual(later["checks"]["encryption"]["key_version"], first["checks"]["encryption"]["key_version"])

    def test_wrong_key_stopped_before_the_trial_site(self):
        report = self.evidence["CC-P177-C"]["report"]
        self.assertEqual(report["status"], "fail")
        self.assertIn("does not open with key version", report["error"])
        self.assertEqual(report["checks"]["counts"], {})
        self.assertTrue(all(report["cleanup"].values()))


if __name__ == "__main__":
    unittest.main()
