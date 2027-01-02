# SPDX-License-Identifier: MIT
"""Install, upgrade, failure, rollback and resume of a backend release.

The tests run as part of test_remote.RemoteScripts with the harness of remote_harness.py.
"""

import json

from remote_harness import IDENTITY_DOMAIN, SITE, commit


class LifecycleCases:
    """Install, upgrade, failure, rollback and resume of a backend release."""

    def test_first_release_needs_the_first_install_flag(self):
        outcome = self.apply("alpha", self.backend(1))
        self.assertNotEqual(outcome.returncode, 0)
        self.assertIn("first install", outcome.stderr)
        self.assertEqual(self.calls(), [])

    def test_first_install_migrates_then_starts(self):
        outcome = self.apply("alpha", self.backend(1), ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        pull = self.index(" pull --quiet")
        migrate = self.index(f"bench --site {SITE} migrate")
        start = self.index("--remove-orphans")
        reload = self.index("caddy reload")
        self.assertLess(pull, migrate)
        self.assertLess(migrate, start)
        self.assertLess(start, reload)
        self.assertFalse(any("backup" in line for line in self.calls()))
        self.assertEqual(self.link("alpha", "backend-current"), f"releases/backend-{commit(1)[:12]}-b1")
        self.assertFalse((self.root / "alpha" / "backend-pending").is_symlink())
        site = (self.root / "edge" / "sites" / "alpha.caddy").read_text()
        self.assertIn(f"\npass.alpha.{IDENTITY_DOMAIN} {{", site)
        self.assertIn(f"{SITE} {{", site)
        self.assertIn("reverse_proxy alpha-keycloak:8080", site)
        self.assertNotIn("__", site)
        # The identity gateway starts empty: every path answers 404 (AJA-4396, section 5).
        gateway = site.split(f"\napi.alpha.{IDENTITY_DOMAIN} {{\n", 1)[1].split("\n}\n", 1)[0]
        self.assertNotIn("reverse_proxy", gateway)
        self.assertIn("respond 404", gateway)

    def test_first_install_starts_again_after_the_site_was_created(self):
        # First install stops at "site does not exist"; the person creates the site and runs the
        # same command again. No release runs yet, so there is nothing to protect.
        first = self.apply("alpha", self.backend(1), ATONOTA_FIRST_INSTALL="1", FAKE_FAIL="list-apps")
        self.assertNotEqual(first.returncode, 0)
        self.assertIn("does not exist", first.stderr)
        # The first install steps also remove backend-pending before the second run.
        (self.root / "alpha" / "backend-pending").unlink()
        again = self.apply("alpha", self.backend(1), ATONOTA_FIRST_INSTALL="1")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(1))

    def test_long_worker_stops_before_backup_when_present(self):
        self.first_install()
        apply_process = self.apply("alpha", self.backend(2),
                            FAKE_SERVICES="tenant-web tenant-worker tenant-worker-long keycloak identity-sync")
        self.assertEqual(apply_process.returncode, 0, apply_process.stderr)
        stop = self.index(" stop tenant-frontend")
        self.assertIn("tenant-worker-long", self.calls()[stop].split())
        self.assertLess(stop, self.index("backup --with-files"))

    def test_early_failure_never_rolls_back_the_healthy_release(self):
        # The release never reached the server whole; the running one is healthy (finding E1).
        self.first_install()
        outcome = self.apply("alpha", self.backend(2), drop=("Caddyfile",))
        self.assertNotEqual(outcome.returncode, 0)
        rolled = self.run_remote("alpha", "rollback", "backend", "--failed", self.release_id(2), "--restore-backup")
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertIn("nothing to roll back", rolled.stdout)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(1))

    def test_pull_failure_keeps_the_old_release_open_without_restore(self):
        # No backup exists yet, so nothing is restored and nothing is stopped (finding E2).
        self.first_install()
        outcome = self.apply("alpha", self.backend(2), FAKE_FAIL=" pull --quiet")
        self.assertNotEqual(outcome.returncode, 0)
        self.log.unlink()
        rolled = self.run_remote("alpha", "rollback", "backend", "--failed", self.release_id(2), "--restore-backup")
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertFalse(any(" down" in line or "restore" in line for line in self.calls()), self.calls())
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(1))
        self.assertFalse((self.root / "alpha" / "backend-pending").is_symlink())

    def test_failure_while_stopped_starts_the_old_release_again(self):
        # Prod without its offsite copy stops in the backup step (finding K6): no down, no restore.
        self.first_install()
        outcome = self.apply("alpha", self.backend(2), FAKE_FAIL="backup --with-files")
        self.assertNotEqual(outcome.returncode, 0)
        self.log.unlink()
        rolled = self.run_remote("alpha", "rollback", "backend", "--failed", self.release_id(2), "--restore-backup")
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertFalse(any(" down" in line or "pg_restore" in line for line in self.calls()), self.calls())
        up = self.index("up --detach --wait")
        self.assertIn(self.release_id(1), self.calls()[up])
        self.assertLess(up, self.index("set-maintenance-mode off"))
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(1))

    def test_failed_migration_without_restore_waits_for_a_person(self):
        # A half migrated database must not open to users (finding 2).
        self.first_install("beta")
        outcome = self.apply("beta", self.backend(2, "beta"), FAKE_FAIL=" migrate")
        self.assertNotEqual(outcome.returncode, 0)
        self.assertEqual(self.link("beta", "backend-pending"), self.release_link(2))
        self.assertEqual((self.root / "beta" / "phase").read_text().split()[0], "migrating")
        self.log.unlink()
        rolled = self.run_remote("beta", "rollback", "backend", "--failed", self.release_id(2))
        self.assertNotEqual(rolled.returncode, 0)
        self.assertIn("person", rolled.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.link("beta", "backend-pending"), self.release_link(2))

    def test_failed_migration_with_restore_uses_the_backup_of_the_failed_release(self):
        self.first_install()
        self.apply("alpha", self.backend(2), FAKE_FAIL=" migrate")
        self.log.unlink()
        rolled = self.run_remote("alpha", "rollback", "backend", "--failed", self.release_id(2), "--restore-backup")
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        down = self.index(" down --remove-orphans")
        restore = self.index("pg_restore")
        up = self.index("--remove-orphans", restore)
        self.assertLess(down, restore)
        self.assertIn(self.release_id(1), self.calls()[up])
        self.assertIn("restored", rolled.stdout)
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(1))
        self.assertEqual(self.link("alpha", "backend-failed"), self.release_link(2))
        self.assertFalse((self.root / "alpha" / "backend-pending").is_symlink())

    def test_missing_backup_stops_before_anything_goes_down(self):
        self.first_install()
        self.apply("alpha", self.backend(2), FAKE_FAIL=" migrate")
        (self.root / "alpha" / "releases" / self.release_id(2) / "backup-before").unlink()
        self.log.unlink()
        rolled = self.run_remote("alpha", "rollback", "backend", "--failed", self.release_id(2), "--restore-backup")
        self.assertNotEqual(rolled.returncode, 0)
        self.assertIn("no backup", rolled.stderr)
        self.assertEqual(self.calls(), [])

    def test_failed_start_after_migration_returns_to_the_old_images(self):
        # Migrations follow the expand and contract rule, so the old release runs on the new schema.
        self.first_install("beta")
        outcome = self.apply("beta", self.backend(2, "beta"), FAKE_FAIL="--wait-timeout 600 --remove-orphans")
        self.assertNotEqual(outcome.returncode, 0)
        self.log.unlink()
        rolled = self.run_remote("beta", "rollback", "backend", "--failed", self.release_id(2))
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        up = self.index("up --detach --wait")
        self.assertIn(self.release_id(1), self.calls()[up])
        self.assertLess(up, self.index("set-maintenance-mode off"))
        self.assertEqual(self.link("beta", "backend-current"), self.release_link(1))

    def test_failed_health_check_rolls_back_the_new_current_release(self):
        self.first_install()
        self.assertEqual(self.apply("alpha", self.backend(2)).returncode, 0)
        rolled = self.run_remote("alpha", "rollback", "backend", "--failed", self.release_id(2))
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(1))
        self.assertEqual(self.link("alpha", "backend-failed"), self.release_link(2))

    def test_release_with_a_passed_health_check_is_not_rolled_back_automatically(self):
        self.first_install()
        self.assertEqual(self.apply("alpha", self.backend(2)).returncode, 0)
        record = {"environment": "alpha", "kind": "backend", "release_id": self.release_id(2), "healthy": True}
        (self.root / "alpha" / "health" / "backend.json").write_text(json.dumps(record))
        self.log.unlink()
        rolled = self.run_remote("alpha", "rollback", "backend", "--failed", self.release_id(2))
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertIn("nothing to roll back", rolled.stdout)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(2))

    def test_rollback_of_a_current_release_returns_to_previous(self):
        self.first_install()
        self.assertEqual(self.apply("alpha", self.backend(2)).returncode, 0)
        rolled = self.run_remote("alpha", "rollback", "backend")
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(1))
        self.assertEqual(self.link("alpha", "backend-failed"), self.release_link(2))

    def test_second_rollback_never_returns_to_the_failed_release(self):
        # The failed release once became "previous", so a second rollback went back to it (finding 4).
        self.first_install()
        self.assertEqual(self.apply("alpha", self.backend(2)).returncode, 0)
        self.assertEqual(self.run_remote("alpha", "rollback", "backend", "--failed", self.release_id(2)).returncode, 0)
        again = self.run_remote("alpha", "rollback", "backend")
        self.assertNotEqual(again.returncode, 0)
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(1))

    def test_same_release_again_after_a_failed_migration_waits_for_a_person(self):
        # A retry rewrote "migrating" to "preparing"; rollback then opened the old release on a
        # half migrated database (review 2, finding E3). The stopped tenant-web fails "exec".
        self.first_install("beta")
        self.apply("beta", self.backend(2, "beta"), FAKE_FAIL=" migrate")
        self.log.unlink()
        again = self.apply("beta", self.backend(2, "beta"), FAKE_FAIL="set-maintenance-mode on")
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("person", again.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.folder_phase("beta", 2), "migrating")
        rolled = self.run_remote("beta", "rollback", "backend", "--failed", self.release_id(2))
        self.assertNotEqual(rolled.returncode, 0)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.link("beta", "backend-pending"), self.release_link(2))

    def test_failed_retry_never_frees_the_next_release(self):
        # A retry that failed while pulling let rollback drop the pending link (finding E3).
        self.first_install("beta")
        self.apply("beta", self.backend(2, "beta"), FAKE_FAIL=" migrate")
        self.apply("beta", self.backend(2, "beta"), FAKE_FAIL=" pull --quiet")
        self.run_remote("beta", "rollback", "backend", "--failed", self.release_id(2))
        self.assertEqual(self.link("beta", "backend-pending"), self.release_link(2))
        self.assertEqual(self.folder_phase("beta", 2), "migrating")
        self.log.unlink()
        third = self.apply("beta", self.backend(3, "beta"))
        self.assertNotEqual(third.returncode, 0)
        self.assertIn("pending", third.stderr)
        self.assertEqual(self.calls(), [])

    def test_retry_after_a_pull_failure_runs_again(self):
        # Before "stopping" the old release runs untouched, so the same release may start again.
        self.first_install()
        self.apply("alpha", self.backend(2), FAKE_FAIL=" pull --quiet")
        outcome = self.apply("alpha", self.backend(2))
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(2))

    def test_resume_migrates_again_and_starts_the_pending_release(self):
        # The way out after a person finished or fixed the migration (finding E3).
        self.first_install()
        self.apply("alpha", self.backend(2), FAKE_FAIL=" migrate")
        backup = (self.root / "alpha" / "releases" / self.release_id(2) / "backup-before").read_text()
        self.log.unlink()
        outcome = self.resume("alpha")
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        calls = self.calls()
        self.assertFalse(any(" stop " in line or "backup" in line or " pull" in line for line in calls), calls)
        self.assertFalse(any("set-maintenance-mode on" in line for line in calls), calls)
        migrate = self.index(f"bench --site {SITE} migrate")
        self.assertIn(self.release_id(2), calls[migrate])
        start = self.index("--wait-timeout 600 --remove-orphans")
        self.assertLess(migrate, start)
        self.assertLess(start, self.index("set-maintenance-mode off"))
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(2))
        self.assertEqual(self.link("alpha", "backend-previous"), self.release_link(1))
        self.assertFalse((self.root / "alpha" / "backend-pending").is_symlink())
        kept = (self.root / "alpha" / "releases" / self.release_id(2) / "backup-before").read_text()
        self.assertEqual(kept, backup)

    def test_resume_after_a_failed_start_skips_the_migration(self):
        self.first_install()
        self.apply("alpha", self.backend(2), FAKE_FAIL="--wait-timeout 600 --remove-orphans")
        self.log.unlink()
        outcome = self.resume("alpha")
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertFalse(any(" migrate" in line for line in self.calls()), self.calls())
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(2))

    def test_rolled_back_release_can_be_applied_again(self):
        # After a restore the database matches the backup, so a new attempt starts from the top.
        self.first_install()
        self.apply("alpha", self.backend(2), FAKE_FAIL=" migrate")
        rolled = self.run_remote("alpha", "rollback", "backend", "--failed", self.release_id(2), "--restore-backup")
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertEqual(self.folder_phase("alpha", 2), "rolled-back")
        outcome = self.apply("alpha", self.backend(2))
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertEqual(self.link("alpha", "backend-current"), self.release_link(2))

    def test_new_release_waits_while_another_one_is_pending(self):
        self.first_install("beta")
        self.apply("beta", self.backend(2, "beta"), FAKE_FAIL=" migrate")
        self.log.unlink()
        outcome = self.apply("beta", self.backend(3, "beta"))
        self.assertNotEqual(outcome.returncode, 0)
        self.assertIn("pending", outcome.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.link("beta", "backend-pending"), self.release_link(2))

    def test_status_sees_a_stopped_service(self):
        # "ps" without --all hid an exited identity-sync (finding 5).
        self.first_install()
        stopped = self.run_remote(
            "alpha", "status", "backend", FAKE_PS="tenant-web running healthy\\nkeycloak running healthy\\nidentity-sync exited \\n"
        )
        self.assertNotEqual(stopped.returncode, 0)
        self.assertIn("identity-sync", stopped.stderr)
        missing = self.run_remote("alpha", "status", "backend", FAKE_PS="tenant-web running healthy\\n")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("keycloak", missing.stderr)
