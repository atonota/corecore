"""Tests for the server side scripts in deploy/remote with a fake docker command.

The fake docker writes every call to a log and runs nothing. The tests check the order of the
release steps, the links and the rollback. They need GNU tools (mv -T, sha256sum), so they run on
Linux, as the Jenkins agents and the servers do. On other systems they are skipped.

The harness lives in remote_harness.py and the tests in the remote_*_cases.py modules, one module
for each responsibility. RemoteScripts joins them, so the test names and the helpers other test
modules borrow (test_remote.RemoteScripts.run_script and others) stay the same.
"""

import unittest

from remote_checks_cases import CheckCases
from remote_harness import (
    DEPLOY,
    DOMAIN,
    FAKE_DOCKER,
    FAKE_GPG,
    IDENTITY_DOMAIN,
    RQ_JOB_FAILURE_TTL_LIMIT,
    SITE,
    RemoteHarness,
    commit,
    gnu_tools,
    public_edge,
    release,
    test_settings,
)
from remote_lifecycle_cases import LifecycleCases
from remote_restore_cases import RestoreCases
from remote_web_cases import WebCases

__all__ = [
    "DEPLOY", "DOMAIN", "FAKE_DOCKER", "FAKE_GPG", "IDENTITY_DOMAIN", "RQ_JOB_FAILURE_TTL_LIMIT", "SITE",
    "RemoteHarness", "RemoteScripts", "commit", "gnu_tools", "public_edge", "release", "test_settings",
]


@unittest.skipUnless(gnu_tools(), "needs GNU coreutils (Linux)")
class RemoteScripts(LifecycleCases, RestoreCases, CheckCases, WebCases, RemoteHarness, unittest.TestCase):
    """The deploy/remote scripts with a fake docker, grouped by responsibility."""

    # These tests keep their place here: the naming baseline lists their names for this file.

    def test_next_release_stops_writers_before_the_backup(self):
        # Writes between the backup and the stop were lost on restore (review 1, finding 3).
        self.first_install()
        result = self.apply("alpha", self.backend(2))
        self.assertEqual(result.returncode, 0, result.stderr)
        pull = self.index(" pull --quiet")
        maintenance = self.index("set-maintenance-mode on")
        stop = self.index(" stop tenant-frontend")
        backup = self.index("backup --with-files")
        dump = self.index("pg_dump")
        sync_backup = self.index("identity_sync.sqlite3")
        stop_web = self.index(" stop tenant-web")
        migrate = self.index(" migrate")
        self.assertLess(pull, maintenance)
        self.assertLess(maintenance, stop)
        self.assertNotIn("tenant-worker-long", self.calls()[stop].split())
        for writer in ("tenant-worker", "tenant-socket", "identity-sync", "keycloak"):
            self.assertIn(writer, self.calls()[stop])
        self.assertLess(stop, backup)
        self.assertLess(stop, dump)
        self.assertLess(stop, sync_backup)
        self.assertNotIn(" exec ", self.calls()[sync_backup], "identity-sync is stopped; use run")
        self.assertLess(max(backup, dump, sync_backup), stop_web)
        self.assertLess(stop_web, migrate)
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(2))
        self.assertEqual(self.link("alpha", "backend-previous"), self.release_link(1))
        backups = list((self.root / "alpha" / "backups").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertTrue((backups[0] / "SHA256SUMS").is_file())

    def test_resume_refuses_a_release_that_stopped_before_its_backup(self):
        # Without a backup the migration must not start; rollback starts the old release instead.
        self.first_install()
        self.apply("alpha", self.backend(2), FAKE_FAIL="backup --with-files")
        self.log.unlink()
        result = self.resume("alpha")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("rollback", result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.folder_phase("alpha", 2), "backing-up")

    def test_prod_refuses_a_release_without_offsite_backup(self):
        offsite = self.etc / "prod" / "offsite.env"
        test_settings.write_env(offsite, test_settings.filled("offsite"))
        self.first_install("prod")
        offsite.unlink()
        result = self.apply("prod", self.backend(2, "prod"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("offsite", result.stderr)
        self.assertFalse(any("set-maintenance-mode on" in line for line in self.calls()))
        self.assertEqual(self.link("prod", "backend-current"), f"releases/backend-{commit(1)[:12]}-b1")
        self.log.unlink(missing_ok=True)
        rolled = self.run_remote("prod", "rollback", "backend", "--failed", self.release_id(2))
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertEqual(self.calls(), [], "prod keeps running; no restart (finding K6)")


if __name__ == "__main__":
    unittest.main()
