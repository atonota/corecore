import pathlib
import unittest

DEPLOY = pathlib.Path(__file__).resolve().parents[1]


class IdentityHATest(unittest.TestCase):
    def test_both_stacks_define_cluster_and_replica(self):
        for name in ("stack.yaml", "stack.tenantless.yaml"):
            with self.subTest(name=name):
                stack = (DEPLOY / "compose" / name).read_text()
                self.assertIn("  keycloak-peer:", stack)
                self.assertIn("KC_CACHE: ispn", stack)
                self.assertIn("KC_CACHE_STACK: jdbc-ping", stack)
                self.assertIn("  keycloak-db-replica:", stack)
                self.assertIn("pg_basebackup", stack)
                self.assertIn("pg_is_in_recovery()", stack)

    def test_daily_backup_encrypts_before_mandatory_verified_copy(self):
        timer = (DEPLOY / "host" / "identity-backup@.timer").read_text()
        backup = (DEPLOY / "remote" / "identity-backup").read_text()
        self.assertIn("OnCalendar=daily", timer)
        self.assertIn("${ATONOTA_OFFSITE_REMOTE:?", backup)
        fingerprints = [backup.index(term) for term in ("--encrypt", "rclone copy", "rclone check")]
        self.assertEqual(fingerprints, sorted(fingerprints))
