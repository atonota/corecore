# SPDX-License-Identifier: MIT
"""CC-P176: the backup holds the Press database and the Press Agent database.

remote/backup and remote/restore run here as they run on the server. Only docker is a fake.
The fake keeps the Press database (MariaDB on the server) in a SQLite file, so the test can
count the sites and the subscriptions after the restore. GnuPG, sha256sum and the Press Agent
job database (SQLite on the server too) are real.

CC-P176-A: the backup holds two encrypted Press dumps and one digest file for each dump.
CC-P176-B: the restore loads both dumps into an empty stack. The site and subscription counts
of the restored Press database equal the counts of the source.

The scripts need GNU coreutils and GnuPG, so the tests run on Linux, as the servers do.
"""

import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
REMOTE = DEPLOY / "remote"
sys.path.insert(0, str(REMOTE))
sys.path.insert(0, str(DEPLOY / "tests"))
# A cache folder in deploy/remote would break the scan of the remote scripts (test_settings.py).
sys.dont_write_bytecode = True

import settings  # noqa: E402
import test_settings  # noqa: E402

ENV = "alpha"
TENANT_SITE = "demo.app.alpha.example.test"
PRESS_SITE = "press.alpha.example.test"
PRESS_DB = "_0123456789abcdef"
DUMPS = ("press-db.sql.gpg", "press-agent.sqlite3.gpg")

# A fake docker command. It writes every call to a log. Calls on the Press database go to SQLite
# files: FAKE_SOURCE is the running Press database, FAKE_TARGET the database of the empty stack.
FAKE_DOCKER = r'''#!/usr/bin/env python3
import io, os, sqlite3, sys, tarfile
words = sys.argv[1:]
line = " ".join(words)
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(line + "\n")
fail = os.environ.get("FAKE_FAIL")
if fail and fail in line:
    sys.exit(1)
out = sys.stdout.buffer
if "mariadb-dump" in line:
    source = sqlite3.connect(os.environ["FAKE_SOURCE"])
    out.write(("\n".join(source.iterdump()) + "\n").encode())
elif "DROP DATABASE" in line:
    target = os.environ["FAKE_TARGET"]
    if os.path.exists(target):
        os.unlink(target)
    sqlite3.connect(target).close()
elif "COUNT(*)" in line:
    target = sqlite3.connect(os.environ["FAKE_TARGET"])
    row = target.execute("SELECT (SELECT COUNT(*) FROM tabSite), (SELECT COUNT(*) FROM tabSubscription)").fetchone()
    out.write(("%d\t%d\n" % row).encode())
elif "tenant-db" in words and "mariadb" in line:
    script = sys.stdin.read()
    target = sqlite3.connect(os.environ["FAKE_TARGET"])
    target.executescript(script)
    target.commit()
elif "site_config.json" in line:
    out.write((os.environ["FAKE_DB_NAME"] + "\n").encode())
elif "tar -C" in line and "-cf -" in line:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name in ("stamp-database.sql.gz", "stamp-files.tar", "stamp-private-files.tar"):
            archive.addfile(tarfile.TarInfo(name), io.BytesIO(b""))
    out.write(buffer.getvalue())
elif "pg_dump" in line:
    out.write(b"dump\n")
elif "identity_sync.sqlite3" in line and "mode=ro" in line:
    out.write(b"sqlite\n")
else:
    sys.stdin.buffer.read()
'''


def run_tool(command, **options):
    """Run one program with a list of arguments and no shell. A bare name is looked up in PATH."""
    program = shutil.which(command[0], path=options.get("env", os.environ).get("PATH"))
    if program is None:
        raise FileNotFoundError(command[0])
    return subprocess.run([program, *command[1:]], capture_output=True, timeout=120, **options)


def gnu_tools():
    if not shutil.which("mv"):
        return False
    probe = run_tool(["mv", "--version"], text=True)
    return probe.returncode == 0 and "GNU" in probe.stdout


def press_database(path, sites, subscriptions):
    """A Press database with only the two tables the acceptance counts."""
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE tabSite (name TEXT PRIMARY KEY, status TEXT)")
    connection.execute("CREATE TABLE tabSubscription (name TEXT PRIMARY KEY, site TEXT)")
    connection.executemany("INSERT INTO tabSite VALUES (?, 'Active')",
                           [(f"site-{number}.example.test",) for number in range(sites)])
    connection.executemany("INSERT INTO tabSubscription VALUES (?, ?)",
                           [(f"SUB-{number}", f"site-{number % sites}.example.test")
                            for number in range(subscriptions)])
    connection.commit()
    connection.close()


def agent_database(path, jobs):
    """A Press Agent job database: Agent keeps its jobs in SQLite."""
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE job (id INTEGER PRIMARY KEY, name TEXT, status TEXT)")
    connection.executemany("INSERT INTO job (name, status) VALUES (?, 'Success')",
                           [(f"Backup Site {number}",) for number in range(jobs)])
    connection.commit()
    connection.close()


def count(path, query):
    connection = sqlite3.connect(path)
    try:
        return connection.execute(query).fetchone()[0]
    finally:
        connection.close()


@unittest.skipUnless(gnu_tools() and shutil.which("gpg"), "needs GNU coreutils and GnuPG (Linux)")
class PressBackup(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.root = self.folder / "srv"
        self.etc = self.folder / "etc"
        self.log = self.folder / "docker.log"
        fake_bin = self.folder / "bin"
        fake_bin.mkdir()
        (fake_bin / "docker").write_text(FAKE_DOCKER)
        (fake_bin / "docker").chmod(0o755)
        self.gnupg = self.folder / "gnupg"
        self.gnupg.mkdir(mode=0o700)
        self.source = self.folder / "press-source.sqlite3"
        self.target = self.folder / "press-target.sqlite3"
        self.agent = self.folder / "agent" / "jobs.sqlite3"
        self.agent.parent.mkdir()
        press_database(self.source, sites=3, subscriptions=5)
        agent_database(self.agent, jobs=4)
        self.environment = {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "FAKE_LOG": str(self.log),
            "FAKE_SOURCE": str(self.source),
            "FAKE_TARGET": str(self.target),
            "FAKE_DB_NAME": PRESS_DB,
            "ATONOTA_ROOT": str(self.root),
            "ATONOTA_ETC": str(self.etc),
            "GNUPGHOME": str(self.gnupg),
        }
        self.recipient = self.make_key()
        self.release = self.release_folder(press=True)
        self.write_press_settings()

    def make_key(self):
        run_tool(["gpg", "--batch", "--passphrase", "", "--quick-gen-key",
                  "Backup Test <backup@example.invalid>", "future-default", "default", "never"],
                 env=self.environment, check=True)
        listing = run_tool(["gpg", "--batch", "--with-colons", "--list-keys"], env=self.environment,
                           check=True, text=True).stdout
        return next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))

    def release_folder(self, press):
        folder = self.root / ENV / "releases" / "backend-000000000001-b1"
        folder.mkdir(parents=True)
        (folder / "host.env").write_text(
            f"ATONOTA_ENV={ENV}\nATONOTA_TENANT_SITES={TENANT_SITE}\nATONOTA_TENANTLESS=0\n"
            f"ATONOTA_PRESS_ENABLED={1 if press else 0}\nATONOTA_PRESS_HOST={PRESS_SITE}\n"
            "ATONOTA_REQUIRE_OFFSITE_BACKUP=0\n")
        (folder / "release.env").write_text("COMPOSE_PROFILES=press\n" if press else "COMPOSE_PROFILES=\n")
        components = {"tenant": {}, "keycloak": {}, "identity-sync": {}}
        if press:
            components["press"] = {}
        (folder / "release.json").write_text(
            '{"release_id": "backend-000000000001-b1", "components": %s}' % str(components).replace("'", '"'))
        return folder

    def write_press_settings(self, **changes):
        settings_of_press = {"ATONOTA_PRESS_BACKUP_RECIPIENT": self.recipient,
                             "ATONOTA_PRESS_AGENT_DB": str(self.agent), **changes}
        path = self.etc / ENV / "press-backup.env"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(f"{key}={setting}\n" for key, setting in settings_of_press.items()))
        path.chmod(0o600)

    def run_script(self, name, *arguments, **extra):
        return run_tool([str(REMOTE / name), *arguments], env={**self.environment, **extra},
                        stdin=subprocess.DEVNULL, text=True)

    def backup(self):
        backup_run = self.run_script("backup", ENV, str(self.release))
        self.assertEqual(backup_run.returncode, 0, backup_run.stderr)
        return Path(backup_run.stdout.strip().splitlines()[-1])

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_backup_holds_two_encrypted_press_dumps_with_digests(self):
        """CC-P176-A: the backup holds both Press dumps and their digests."""
        backup = self.backup()
        for name in DUMPS:
            dump = backup / name
            self.assertTrue(dump.is_file(), f"{name} is missing from the backup")
            encrypted = dump.read_bytes()
            # Encrypted: no table name or job name of the source is readable in the file.
            for plain in (b"tabSite", b"tabSubscription", b"Backup Site", b"SQLite format"):
                self.assertNotIn(plain, encrypted, f"{name} is not encrypted")
            digest = backup / f"{name}.sha256"
            self.assertTrue(digest.is_file(), f"the digest of {name} is missing")
            check = run_tool(["sha256sum", "--check", "--status", digest.name], cwd=backup)
            self.assertEqual(check.returncode, 0, f"the digest of {name} does not match")
            listed = (backup / "SHA256SUMS").read_text()
            self.assertIn(f"./{name}\n", listed)
            self.assertIn(f"./{name}.sha256\n", listed)
            # The private key opens the dump.
            opened = run_tool(["gpg", "--batch", "--decrypt", str(dump)], env=self.environment)
            self.assertEqual(opened.returncode, 0, opened.stderr)
        # No plain copy of a Press dump stays in the backup folder.
        self.assertEqual(sorted(path.name for path in backup.iterdir() if "press" in path.name),
                         sorted([*DUMPS, *(f"{name}.sha256" for name in DUMPS)]))
        # The dump reads the database of the Press site, and mariadb-dump gets no password argument.
        dump_call = next(line for line in self.calls() if "mariadb-dump" in line)
        self.assertIn(PRESS_DB, dump_call)
        self.assertIn("--single-transaction", dump_call)
        self.assertNotIn("--password", dump_call)

    def test_restore_loads_the_press_dumps_into_an_empty_stack(self):
        """CC-P176-B: an empty stack gets the same site and subscription counts."""
        backup = self.backup()
        # The empty stack: a new Press site with an empty database and no Agent job database.
        self.agent.unlink()
        self.agent.with_name("jobs.sqlite3-wal").write_bytes(b"stale")
        self.assertFalse(self.target.exists())
        restore_run = self.run_script("restore", ENV, str(self.release), str(backup))
        self.assertEqual(restore_run.returncode, 0, restore_run.stderr)
        self.assertEqual(count(self.target, "SELECT COUNT(*) FROM tabSite"),
                         count(self.source, "SELECT COUNT(*) FROM tabSite"))
        self.assertEqual(count(self.target, "SELECT COUNT(*) FROM tabSubscription"),
                         count(self.source, "SELECT COUNT(*) FROM tabSubscription"))
        self.assertEqual(count(self.agent, "SELECT COUNT(*) FROM job"), 4)
        self.assertFalse(self.agent.with_name("jobs.sqlite3-wal").exists())
        self.assertIn("press: 3 sites, 5 subscriptions", restore_run.stdout + restore_run.stderr)
        # The dump goes into the database of the Press site of the new stack, after a clean drop.
        calls = self.calls()
        drop = next(number for number, line in enumerate(calls) if "DROP DATABASE" in line)
        load = next(number for number, line in enumerate(calls)
                    if "tenant-db" in line and "mariadb" in line and "DROP" not in line
                    and "COUNT" not in line and "mariadb-dump" not in line and number > drop)
        self.assertIn(PRESS_DB, calls[load])
        # No plain Press dump stays on the server after the restore.
        leftovers = [path for path in Path(tempfile.gettempdir()).glob("press-restore.*")]
        self.assertEqual(leftovers, [])

    def test_restore_refuses_a_damaged_press_dump_before_any_change(self):
        backup = self.backup()
        dump = backup / "press-db.sql.gpg"
        damaged = bytearray(dump.read_bytes())
        damaged[-3] ^= 1
        dump.write_bytes(damaged)
        # The list is written again, so only the digest file of the dump sees the damage.
        listing = backup / "SHA256SUMS"
        listing.write_text("".join(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  ./{path.relative_to(backup).as_posix()}\n"
            for path in sorted(backup.rglob("*")) if path.is_file() and path != listing))
        self.log.unlink()
        refused = self.run_script("restore", ENV, str(self.release), str(backup))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("press-db.sql.gpg", refused.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.target.exists())

    def test_restore_refuses_press_dumps_it_cannot_open_before_any_change(self):
        backup = self.backup()
        self.log.unlink()
        other = self.folder / "other-gnupg"
        other.mkdir(mode=0o700)
        refused = self.run_script("restore", ENV, str(self.release), str(backup), GNUPGHOME=str(other))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("cannot decrypt", refused.stderr)
        self.assertEqual(self.calls(), [])

    def test_backup_without_press_holds_no_press_dump(self):
        shutil.rmtree(self.release)
        self.release = self.release_folder(press=False)
        backup = self.backup()
        self.assertFalse(any("press" in path.name for path in backup.iterdir()))
        self.assertFalse(any("mariadb-dump" in line for line in self.calls()))

    def test_backup_refuses_an_invalid_recipient(self):
        self.write_press_settings(ATONOTA_PRESS_BACKUP_RECIPIENT="not-a-fingerprint")
        refused = self.run_script("backup", ENV, str(self.release))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("fingerprint", refused.stderr)


class PressBackupSettings(unittest.TestCase):
    def test_press_needs_the_press_backup_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            etc = Path(directory)
            test_settings.fill_server(etc, ENV, press=True)
            lists = DEPLOY / "settings"
            self.assertEqual(settings.check_files(ENV, lists, etc, press=True), [])
            (etc / ENV / "press-backup.env").unlink()
            problems = settings.check_files(ENV, lists, etc, press=True)
            self.assertTrue(any("press-backup.env: file is missing" in problem for problem in problems), problems)
            # Without Press the file is not needed.
            self.assertEqual(settings.check_files(ENV, lists, etc, press=False), [])


if __name__ == "__main__":
    unittest.main()
