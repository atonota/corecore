# SPDX-License-Identifier: MIT
"""CC-P192: the backup of a failed release comes back after a first rollback, too.

remote/apply and remote/rollback run here as they run on the server. Only docker is a fake,
so no live server is touched. The harness comes from test_remote.py.

Release 2 fails while it starts, so a backup was taken and backend-pending names it. The first
"rollback" returns to release 1 and drops backend-pending. Release 2 stays in backend-failed.

CC-P192-A: "rollback --restore-backup" then restores the backup of release 2 into release 1.
CC-P192-B: release 3 was installed in between. The script loads no backup and stops nothing.
CC-P192-C: the backup folder is damaged. The script fails and stops nothing.

The scripts need GNU coreutils, so the tests run on Linux, as the servers do.
"""

import sys
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEPLOY))
sys.path.insert(0, str(DEPLOY / "tests"))
# A cache folder in deploy/remote would break the scan of the remote scripts (test_settings.py).
sys.dont_write_bytecode = True

import test_remote  # noqa: E402

START_FAILS = "--wait-timeout 600 --remove-orphans"


def borrow(source, *names):
    """Copy helper methods of a test class without its tests."""
    return {name: getattr(source, name) for name in names}


@unittest.skipUnless(test_remote.gnu_tools(), "needs GNU coreutils (Linux)")
class RestoreAfterFirstRollback(unittest.TestCase):
    locals().update(borrow(test_remote.RemoteScripts, "setUp", "incoming", "run_script", "apply",
                           "backend", "run_remote", "calls", "index", "link", "first_install",
                           "release_link", "release_id"))

    def release_folder(self, number):
        return self.root / "alpha" / "releases" / self.release_id(number)

    def first_rollback(self):
        """Release 2 fails while it starts; the first rollback returns to release 1."""
        self.first_install()
        failed = self.apply("alpha", self.backend(2), FAKE_FAIL=START_FAILS)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(self.link("alpha", "backend-pending"), self.release_link(2))
        rolled = self.run_remote("alpha", "rollback", "backend", "--failed", self.release_id(2))
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertFalse((self.root / "alpha" / "backend-pending").is_symlink())
        self.assertEqual(self.link("alpha", "backend-failed"), self.release_link(2))
        # The first rollback names the release it returned to in the failed release folder.
        returned_to = (self.release_folder(2) / "returned-to").read_text().strip()
        self.assertEqual(returned_to, self.release_id(1))
        self.log.unlink()

    def assert_nothing_stopped(self, refused_run):
        self.assertNotEqual(refused_run.returncode, 0)
        self.assertIn("nothing was stopped or restored", refused_run.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.release_folder(2) / "backup-restored").exists())

    def test_restore_after_first_rollback_uses_the_backup_of_the_failed_release(self):
        """CC-P192-A: rollback, then rollback --restore-backup restores the backup of release 2."""
        self.first_rollback()
        backup = (self.release_folder(2) / "backup-before").read_text().strip()
        restored = self.run_remote("alpha", "rollback", "backend", "--restore-backup")
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertIn(f"restored {backup} into alpha", restored.stdout)
        down = self.index(" down --remove-orphans")
        restore = self.index("pg_restore")
        up = self.index("--remove-orphans", restore)
        self.assertLess(down, restore)
        # Release 1 runs, so release 1 goes down, gets the backup and starts again.
        self.assertIn(self.release_id(1), self.calls()[down])
        self.assertIn(self.release_id(1), self.calls()[up])
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(1))
        self.assertEqual(self.link("alpha", "backend-failed"), self.release_link(2))
        self.assertEqual((self.release_folder(2) / "backup-restored").read_text().strip(), backup)
        # The same backup never comes back a second time without a person.
        self.log.unlink()
        again = self.run_remote("alpha", "rollback", "backend", "--restore-backup")
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("restored before", again.stderr)
        self.assertEqual(self.calls(), [])

    def test_restore_is_refused_when_another_release_runs(self):
        """CC-P192-B: release 3 came in between; no backup is loaded and nothing stops."""
        self.first_rollback()
        installed = self.apply("alpha", self.backend(3))
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(3))
        self.log.unlink()
        refused = self.run_remote("alpha", "rollback", "backend", "--restore-backup")
        self.assert_nothing_stopped(refused)
        self.assertIn(self.release_id(3), refused.stderr)
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(3))

    def test_damaged_backup_stops_nothing(self):
        """CC-P192-C: the backup folder is damaged; the script fails before anything stops."""
        self.first_rollback()
        backup = Path((self.release_folder(2) / "backup-before").read_text().strip())
        (backup / "keycloak.dump").write_text("changed after the backup\n")
        refused = self.run_remote("alpha", "rollback", "backend", "--restore-backup")
        self.assert_nothing_stopped(refused)
        self.assertIn("damaged", refused.stderr)
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(1))


if __name__ == "__main__":
    unittest.main()
