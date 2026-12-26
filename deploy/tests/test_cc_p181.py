# SPDX-License-Identifier: MIT
"""CC-P181: the release migrates the Press site, and the restore brings the Press data back.

remote/apply and remote/restore run here as they run on the server. Only docker is a fake.
The harnesses come from test_remote.py (apply) and test_cc_p176.py (backup and restore).

CC-P181-A: a release with the Press profile on runs "bench migrate" on the Press site too.
CC-P181-B: a backup with the Press dumps brings back the Press and the Press Agent databases.
CC-P181-C: the Press profile is on, but the backup holds no Press dump. The restore stops
before it changes anything.

The scripts need GNU coreutils (and GnuPG for the restore), so the tests run on Linux, as the
servers do.
"""

import shutil
import sys
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEPLOY))
sys.path.insert(0, str(DEPLOY / "tests"))
# A cache folder in deploy/remote would break the scan of the remote scripts (test_settings.py).
sys.dont_write_bytecode = True

import release  # noqa: E402
import test_cc_p176  # noqa: E402
import test_remote  # noqa: E402

PRESS_HOST = release.load_environments()["alpha"]["ATONOTA_PRESS_HOST"]
PRESS_MIGRATE = f"press-web bench --site {PRESS_HOST} migrate"


def borrow(source, *names):
    """Copy helper methods of a test class without its tests."""
    return {name: getattr(source, name) for name in names}


@unittest.skipUnless(test_remote.gnu_tools(), "needs GNU coreutils (Linux)")
class PressMigrate(unittest.TestCase):
    locals().update(borrow(test_remote.RemoteScripts, "setUp", "incoming", "run_script", "apply",
                           "backend", "press_backend", "calls", "index"))

    def test_release_with_press_migrates_the_press_site(self):
        """CC-P181-A: the Press site is migrated with the tenant sites, before the start."""
        apply_run = self.apply("alpha", self.press_backend(1), press_enabled=1, ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(apply_run.returncode, 0, apply_run.stderr)
        tenant = self.index(f"bench --site {test_remote.SITE} migrate")
        press = self.index(PRESS_MIGRATE)
        start = self.index("--remove-orphans")
        self.assertLess(tenant, press)
        self.assertLess(press, start)
        # The Press site needs its database and its Redis before the migration.
        databases = self.index("tenant-db")
        self.assertLess(databases, press)
        self.assertIn("press-redis-cache", self.calls()[databases])
        self.assertIn("press-redis-queue", self.calls()[databases])

    def test_failed_press_migration_stops_before_the_start(self):
        apply_run = self.apply("alpha", self.press_backend(1), press_enabled=1, ATONOTA_FIRST_INSTALL="1",
                            FAKE_FAIL=PRESS_MIGRATE)
        self.assertNotEqual(apply_run.returncode, 0)
        self.assertFalse(any("--remove-orphans" in line for line in self.calls()))

    def test_release_without_press_does_not_migrate_a_press_site(self):
        apply_run = self.apply("alpha", self.press_backend(1), press_enabled=0, ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(apply_run.returncode, 0, apply_run.stderr)
        self.assertFalse(any("press-web" in line for line in self.calls()))


@unittest.skipUnless(test_cc_p176.gnu_tools() and shutil.which("gpg"), "needs GNU coreutils and GnuPG (Linux)")
class PressRestore(unittest.TestCase):
    locals().update(borrow(test_cc_p176.PressBackup, "setUp", "make_key", "release_folder",
                           "write_press_settings", "run_script", "backup", "calls"))

    def test_restore_brings_back_both_press_databases(self):
        """CC-P181-B: the Press database and the Press Agent database come back."""
        backup = self.backup()
        test_cc_p176.agent_database(self.agent.with_name("changed.sqlite3"), jobs=9)
        self.agent.with_name("changed.sqlite3").replace(self.agent)
        restore_run = self.run_script("restore", test_cc_p176.ENV, str(self.release), str(backup))
        self.assertEqual(restore_run.returncode, 0, restore_run.stderr)
        self.assertEqual(test_cc_p176.count(self.target, "SELECT COUNT(*) FROM tabSite"), 3)
        self.assertEqual(test_cc_p176.count(self.target, "SELECT COUNT(*) FROM tabSubscription"), 5)
        self.assertEqual(test_cc_p176.count(self.agent, "SELECT COUNT(*) FROM job"), 4)

    def test_restore_without_press_dumps_stops_before_any_change(self):
        """CC-P181-C: Press is on, the backup has no Press dump: nothing changes."""
        shutil.rmtree(self.release)
        self.release = self.release_folder(press=False)
        backup = self.backup()
        self.assertFalse(any("press" in path.name for path in backup.iterdir()))
        shutil.rmtree(self.release)
        self.release = self.release_folder(press=True)
        self.log.unlink()
        agent_before = self.agent.read_bytes()
        refused = self.run_script("restore", test_cc_p176.ENV, str(self.release), str(backup))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("no Press dump", refused.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.target.exists())
        self.assertEqual(self.agent.read_bytes(), agent_before)


if __name__ == "__main__":
    unittest.main()
