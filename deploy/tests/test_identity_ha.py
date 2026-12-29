import os
import pathlib
import re
import shutil
import tempfile
import unittest

import test_remote

DEPLOY = pathlib.Path(__file__).resolve().parents[1]


class IdentityHATest(unittest.TestCase):
    run_script = test_remote.RemoteScripts.run_script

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

    def test_every_named_volume_in_use_is_declared(self):
        """Docker Compose refuses the whole file when a service uses an undeclared volume."""
        for path in sorted((DEPLOY / "compose").glob("*.yaml")):
            with self.subTest(name=path.name):
                text = path.read_text()
                block = re.search(r"(?ms)^volumes:\n(.*?)(?=^\S|\Z)", text)
                declared = set(re.findall(r"(?m)^  ([a-z][a-z0-9-]*):", block.group(1))) if block else set()
                used = set(re.findall(r"(?m)(?:^\s+- |volumes: \[|, )\"?([a-z][a-z0-9-]*):/", text))
                self.assertEqual(used - declared, set())

    def test_daily_backup_encrypts_before_mandatory_verified_copy(self):
        timer = (DEPLOY / "host" / "identity-backup@.timer").read_text()
        backup = (DEPLOY / "remote" / "identity-backup").read_text()
        self.assertIn("OnCalendar=daily", timer)
        self.assertIn("${ATONOTA_OFFSITE_REMOTE:?", backup)
        steps = [backup.index(term) for term in ("--encrypt", "rclone copy", "rclone check")]
        self.assertEqual(steps, sorted(steps))

    def test_backup_requires_encryption_and_verified_remote_copy(self):
        for failure, expected in (
            ("missing-remote", ""),
            ("encrypt", "encrypt"),
            ("verify", "encryptcopycheck"),
            ("", "encryptcopycheck"),
        ):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                script = root / "identity-backup"
                shutil.copy2(DEPLOY / "remote" / script.name, script)
                (root / "common.sh").write_text(
                    'check_env_name() { test "$1" = prod; }\n'
                    'load_host_env() { . "$1"; }\n'
                    'fail() { exit 1; }\n'
                    'stack() { printf plaintext; }\n'
                )
                release = root / "prod" / "backend-current"
                release.mkdir(parents=True)
                (release / "host.env").touch()
                remote = "" if failure == "missing-remote" else "offsite:bucket"
                (release.parent / "offsite.env").write_text(
                    f"export ATONOTA_OFFSITE_REMOTE={remote}\n"
                    f"export ATONOTA_IDENTITY_BACKUP_RECIPIENT={'a' * 40}\n"
                )
                programs = {
                    "gpg": """printf encrypt >> "$TRACE"
    [ "$FAILURE" != encrypt ] || exit 1
    while [ "$1" != --output ]; do shift; done
    cat >/dev/null
    printf ciphertext > "$2"
    """,
                    "rclone": """printf %s "$1" >> "$TRACE"
    [ "$1" != copy ] || grep -qx ciphertext "$3/keycloak.dump.gpg" || exit 1
    [ "$1:$FAILURE" != check:verify ]
    """,
                }
                for name, body in programs.items():
                    program = root / name
                    program.write_text("#!/bin/sh\n" + body)
                    program.chmod(0o700)
                trace = root / "trace"
                trace.touch()
                self.environment = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}")
                backup_process = self.run_script(
                    script, "prod", ATONOTA_ROOT=str(root), ATONOTA_ETC=str(root),
                    TRACE=str(trace), FAILURE=failure,
                )
                self.assertEqual(backup_process.returncode == 0, not failure, backup_process.stderr)
                self.assertEqual(trace.read_text(), expected)
