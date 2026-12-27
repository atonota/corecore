# SPDX-License-Identifier: MIT
"""CC-P182: the backup before a release encrypts the identity files.

The tests run deploy/remote/backup and deploy/remote/restore from their command line, as the
release does. A fake docker stands in for the containers and a fake rclone for the offsite store.
gpg is the real program. The trial key lives only in the temporary folder of each test.
Every program runs through RemoteScripts.run_script of test_remote.py: no shell, fixed arguments.

CC-P182-A: an environment with an offsite copy is backed up. The identity files that go
           offsite are encrypted, and SHA256SUMS lists the encrypted files.
CC-P182-B: the recipient key is missing. The backup fails and nothing goes offsite.
CC-P182-C: an encrypted backup is restored. The Keycloak and identity-sync data come back.
"""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_remote  # noqa: E402

REMOTE = Path(__file__).resolve().parents[1] / "remote"
# Plain identity data of the fake containers. It must never reach a file in plain form.
KEYCLOAK_DATA = b"cc-p182 keycloak plain data\n"
SYNC_DATA = b"cc-p182 identity-sync plain data\n"

FAKE_DOCKER = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >>"$FAKE_LOG"
case "$*" in
*"pg_dump"*) printf 'cc-p182 keycloak plain data\n' ;;
*"source.backup(copy)"*) printf 'cc-p182 identity-sync plain data\n' ;;
*"pg_restore"*) cat >"$FAKE_STATE/keycloak.restored" ;;
*"cat >/data/identity_sync.sqlite3"*) cat >"$FAKE_STATE/identity-sync.restored" ;;
*) cat >/dev/null ;;
esac
"""

# rclone copy|check <folder> offsite:<path>: the offsite store is the folder $FAKE_OFFSITE.
FAKE_RCLONE = r"""#!/usr/bin/env bash
set -eu
printf '%s\n' "$*" >>"$FAKE_RCLONE_LOG"
command="$1"
shift
one_way=0
[[ "${1:-}" != --immutable ]] || shift
[[ "${1:-}" != --one-way ]] || { one_way=1; shift; }
target="$FAKE_OFFSITE/${2#offsite:}"
case "$command" in
copy) mkdir -p "$target" && cp -R "$1/." "$target/" ;;
check)
    if [[ "$one_way" == 1 ]]; then
        # Every source file must exist in the store with the same content. Extra store files are allowed.
        (cd "$1" && find . -type f -print0) | while IFS= read -r -d '' file; do cmp -- "$1/$file" "$target/$file"; done
    else
        diff -r "$1" "$target"
    fi
    ;;
*) exit 2 ;;
esac
"""


def tools_present():
    return all(shutil.which(program) for program in ("gpg", "gpgconf", "bash")) and test_remote.gnu_tools()


@unittest.skipUnless(tools_present(), "needs gpg and GNU coreutils (Linux)")
class CcP182IdentityBackupEncryption(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="cc-p182-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.root = self.folder / "srv"
        self.etc = self.folder / "etc"
        self.state = self.folder / "state"
        self.offsite = self.folder / "offsite"
        self.log = self.folder / "docker.log"
        self.rclone_log = self.folder / "rclone.log"
        self.state.mkdir()
        fake_bin = self.folder / "bin"
        fake_bin.mkdir()
        for name, body in (("docker", FAKE_DOCKER), ("rclone", FAKE_RCLONE)):
            (fake_bin / name).write_text(body)
            (fake_bin / name).chmod(0o755)
        self.gnupg = self.folder / "gnupg"
        self.gnupg.mkdir(mode=0o700)
        self.environment = {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "GNUPGHOME": str(self.gnupg),
            "ATONOTA_ROOT": str(self.root),
            "ATONOTA_ETC": str(self.etc),
            "FAKE_LOG": str(self.log),
            "FAKE_STATE": str(self.state),
            "FAKE_OFFSITE": str(self.offsite),
            "FAKE_RCLONE_LOG": str(self.rclone_log),
        }
        self.addCleanup(self.stop_agent, self.gnupg)
        self.fingerprint = self.trial_key()
        self.release = self.root / "prod" / "releases" / "backend-0123456789ab-b1"
        self.release.mkdir(parents=True)
        (self.release / "host.env").write_text(
            "ATONOTA_ENV=prod\nATONOTA_TENANT_SITES=\nATONOTA_TENANTLESS=1\nATONOTA_REQUIRE_OFFSITE_BACKUP=1\nATONOTA_PRESS_ENABLED=0\n"
        )
        (self.release / "release.env").write_text("COMPOSE_PROFILES=\n")
        (self.release / "release.json").write_text(json.dumps({"release_id": "backend-0123456789ab-b1"}))

    # The reviewed runner of the deploy tests (test_remote.py): no shell, standard input closed.
    run_script = test_remote.RemoteScripts.run_script

    def stop_agent(self, gnupg):
        self.run_script("gpgconf", "--kill", "gpg-agent", GNUPGHOME=str(gnupg))

    def gpg(self, *arguments):
        return self.run_script("gpg", "--batch", *arguments)

    def trial_key(self):
        made = self.gpg("--passphrase", "", "--quick-gen-key", "cc-p182 deneme <deneme@ornek.test>",
                        "future-default", "default", "never")
        self.assertEqual(made.returncode, 0, made.stderr)
        listing = self.gpg("--with-colons", "--list-keys").stdout
        return next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))

    def write_offsite(self, recipient=True):
        folder = self.etc / "prod"
        folder.mkdir(parents=True, exist_ok=True)
        lines = ["ATONOTA_OFFSITE_REMOTE=offsite:bucket", "RCLONE_CONFIG_OFFSITE_TYPE=s3"]
        if recipient:
            lines.append(f"ATONOTA_IDENTITY_BACKUP_RECIPIENT={self.fingerprint}")
        (folder / "offsite.env").write_text("\n".join(lines) + "\n")

    def run_remote(self, script, *arguments):
        return self.run_script(REMOTE / script, "prod", *arguments)

    def backup(self):
        finished = self.run_remote("backup", str(self.release))
        self.assertEqual(finished.returncode, 0, finished.stderr)
        return Path(finished.stdout.strip())

    def all_files(self):
        # The fake programs hold the plain data in their own text; the trial keyring holds no data.
        skipped = (self.gnupg, self.folder / "bin")
        return [path for path in self.folder.rglob("*")
                if path.is_file() and not any(folder in path.parents for folder in skipped)]

    def assert_no_plain_identity_data(self):
        for path in self.all_files():
            if path.parent == self.state:
                continue
            content = path.read_bytes()
            self.assertNotIn(KEYCLOAK_DATA.strip(), content, path)
            self.assertNotIn(SYNC_DATA.strip(), content, path)

    def test_cc_p182_a_offsite_backup_holds_encrypted_identity_files(self):
        self.write_offsite()
        backup = self.backup()

        names = sorted(path.name for path in backup.iterdir())
        self.assertEqual(names, ["SHA256SUMS", "created-at", "identity-sync.sqlite3.gpg", "keycloak.dump.gpg", "release-id"])
        offsite = self.offsite / "bucket" / "prod" / backup.name
        self.assertEqual(sorted(path.name for path in offsite.iterdir()), names)
        # The encrypted deletion ledger goes after the backup, to its own folder (CC-P187).
        calls = [line.split()[0] for line in self.rclone_log.read_text().splitlines()]
        self.assertEqual(calls, ["copy", "check", "copy", "check"])
        ledger = sorted(path.name for path in (self.offsite / "bucket" / "prod" / "deletion-ledger").iterdir())
        cipher = f"{backup.name}-deletion-ledger.jsonl.gpg"
        self.assertEqual(ledger, [cipher, f"{cipher}.sha256"])
        # The data that went offsite opens only with the trial key and holds the identity data.
        for name, plain in (("keycloak.dump.gpg", KEYCLOAK_DATA), ("identity-sync.sqlite3.gpg", SYNC_DATA)):
            opened = self.gpg("--decrypt", str(offsite / name))
            self.assertEqual(opened.returncode, 0, opened.stderr)
            self.assertEqual(opened.stdout, plain.decode())
        # SHA256SUMS lists the encrypted files, and they pass the check.
        listed = sorted(line.split()[1] for line in (backup / "SHA256SUMS").read_text().splitlines())
        self.assertEqual(listed, ["./created-at", "./identity-sync.sqlite3.gpg", "./keycloak.dump.gpg", "./release-id"])
        for line in (offsite / "SHA256SUMS").read_text().splitlines():
            digest, name = line.split()
            self.assertEqual(hashlib.sha256((offsite / name).read_bytes()).hexdigest(), digest, name)
        # No plain copy of the identity data was written anywhere.
        self.assert_no_plain_identity_data()

    def test_cc_p182_b_missing_recipient_stops_the_backup_before_the_offsite_copy(self):
        self.write_offsite(recipient=False)
        finished = self.run_remote("backup", str(self.release))

        self.assertNotEqual(finished.returncode, 0)
        self.assertIn("ATONOTA_IDENTITY_BACKUP_RECIPIENT", finished.stderr)
        self.assertFalse(self.offsite.exists())
        self.assertFalse(self.rclone_log.exists())
        # The backup stopped before it read any identity data.
        self.assertFalse(self.log.exists())
        self.assertFalse((self.root / "prod" / "backups").exists())

    def test_cc_p182_c_encrypted_backup_restores_keycloak_and_identity_sync(self):
        self.write_offsite()
        backup = self.backup()

        finished = self.run_remote("restore", str(self.release), str(backup))
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assertEqual((self.state / "keycloak.restored").read_bytes(), KEYCLOAK_DATA)
        self.assertEqual((self.state / "identity-sync.restored").read_bytes(), SYNC_DATA)
        calls = self.log.read_text().splitlines()
        drop = next(number for number, line in enumerate(calls) if "dropdb" in line)
        load = next(number for number, line in enumerate(calls) if "pg_restore" in line)
        self.assertLess(drop, load)
        self.assert_no_plain_identity_data()
        self.assertNotIn("PRIVATE KEY", finished.stdout + finished.stderr)

    def test_cc_p182_c_restore_without_the_private_key_changes_no_database(self):
        self.write_offsite()
        backup = self.backup()
        self.log.unlink()
        # Only the public key is on this server; the operator holds the private key.
        secret = self.gpg("--delete-secret-keys", "--yes", self.fingerprint)
        self.assertEqual(secret.returncode, 0, secret.stderr)

        finished = self.run_remote("restore", str(self.release), str(backup))
        self.assertNotEqual(finished.returncode, 0)
        self.assertIn("could not be opened", finished.stderr)
        self.assertFalse(self.log.exists() and "dropdb" in self.log.read_text())
        self.assertEqual(list(self.state.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
