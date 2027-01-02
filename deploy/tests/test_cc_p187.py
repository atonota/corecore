# SPDX-License-Identifier: MIT
"""CC-P187: replay the account deletion ledger when an older backup is restored.

Acceptance criteria:
- CC-P187-A: take a backup, delete an account afterwards, then restore the older backup.
  The deleted account is deleted again before maintenance mode turns off. When the local
  ledger is missing (disaster recovery), restore fetches and decrypts the newest offsite copy.
- CC-P187-B: with an empty deletion ledger, restore completes normally as before.
- CC-P187-C: when replaying deletions fails, restore fails and maintenance mode stays on.

Scope exclusions:
- No personal data (email or person name) is added to the deletion ledger.
- No scheduled job or timer is configured.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

DEPLOY = Path(__file__).resolve().parents[1]
REPO_ROOT = DEPLOY.parent
REMOTE = DEPLOY / "remote"
RUNBOOKS = DEPLOY / "runbooks"
sys.dont_write_bytecode = True
for import_dir in (
    DEPLOY,
    REMOTE,
    DEPLOY / "tests",
    REPO_ROOT / "identity" / "identity_sync",
    REPO_ROOT / "libs" / "oidc_verify",
):
    if str(import_dir) not in sys.path:
        sys.path.insert(0, str(import_dir))

from identity_sync.app import build_app  # noqa: E402
from identity_sync.auth import TokenRejected  # noqa: E402
from identity_sync.config import Settings  # noqa: E402
from identity_sync.mapping import Tenant  # noqa: E402
from identity_sync.server import make_server  # noqa: E402

import release  # noqa: E402
import test_cc_p176  # noqa: E402
import test_remote  # noqa: E402
import test_settings  # noqa: E402

from cc_p187_stand_ins import (  # noqa: E402
    ACTIVE_ACCOUNT_ID,
    ADMIN_SCOPE,
    DIGEST_SECRET,
    EARLY_ACCOUNT_ID,
    ORG_ALPHA_ID,
    POST_BACKUP_ACCOUNT_ID,
    REALM_ID,
    REALM_NAME,
    STAND_IN_DOCKER,
    STAND_IN_GPG,
    STAND_IN_RCLONE,
    StandInIdentityTargets,
    TEAM_ALPHA,
    WEBHOOK_KEY,
)


class DisasterRecoveryRunbookAndScriptContractTests(unittest.TestCase):
    """Cross-platform checks on backup, restore and the disaster recovery runbook (CC-P187)."""

    def test_disaster_recovery_runbook_documents_ledger_and_replay_before_maintenance_ends(self) -> None:
        runbook_text = (RUNBOOKS / "disaster-recovery.md").read_text(encoding="utf-8")
        self.assertIn("deploy/remote/restore", runbook_text)
        self.assertIn("replay-deletions", runbook_text)
        self.assertIn("deletion-ledger", runbook_text)
        self.assertIn("bakım kipi", runbook_text.lower())

    def test_backup_script_copies_encrypted_ledger_outside_dated_backup_folder(self) -> None:
        backup_text = (REMOTE / "backup").read_text(encoding="utf-8")
        self.assertIn("deletion-ledger", backup_text)
        self.assertNotIn('"$out/deletion_ledger', backup_text)
        self.assertNotIn('"$out/deletion-ledger', backup_text)

    def test_restore_script_fetches_offsite_ledger_and_runs_replay_deletions(self) -> None:
        restore_text = (REMOTE / "restore").read_text(encoding="utf-8")
        self.assertIn("deletion-ledger", restore_text)
        self.assertIn("replay-deletions", restore_text)
        self.assertNotIn("set-maintenance-mode off", restore_text)

    def test_no_scheduled_job_added_for_deletion_ledger(self) -> None:
        ledger_timers = list((DEPLOY / "host").glob("*ledger*")) + list((DEPLOY / "host").glob("*deletion*"))
        self.assertEqual(ledger_timers, [])


@unittest.skipUnless(
    test_cc_p176.gnu_tools(),
    "needs GNU coreutils (Linux)",
)
class RestoreDeletionReplayTests(unittest.TestCase):
    """End-to-end execution of remote/backup, remote/restore and remote/rollback (CC-P187-A/B/C)."""

    def setUp(self) -> None:
        self.workspace = Path(tempfile.mkdtemp(prefix="cc-p187-"))
        self.addCleanup(shutil.rmtree, self.workspace, True)
        self.root = self.workspace / "srv"
        self.etc = self.workspace / "etc"
        self.offsite_dir = self.workspace / "offsite"
        self.offsite_dir.mkdir(mode=0o700)
        self.identity_volume = self.workspace / "identity-data"
        self.identity_volume.mkdir(mode=0o700)
        self.state_file = self.workspace / "targets-state.json"
        self.tenant_snapshot = self.workspace / "tenant-snapshot.json"
        self.docker_log = self.workspace / "docker.log"
        self.gnupg_home = self.workspace / "gnupg"
        self.gnupg_home.mkdir(mode=0o700)

        self.state_file.write_text(
            json.dumps(
                {
                    "maintenance_mode": "off",
                    "keycloak_users": {},
                    "press_users": {},
                    "tenant_users": {},
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )

        self.client_credentials = {
            "identity-sync": uuid4().hex,
            "press-service": uuid4().hex,
            f"site-{TEAM_ALPHA}-service": uuid4().hex,
            "identity-sync-operator": uuid4().hex,
            "press-invite-preview": uuid4().hex,
        }
        self.targets = StandInIdentityTargets(self.state_file, self.client_credentials)
        self.addCleanup(self.targets.close)

        fake_bin = self.workspace / "bin"
        fake_bin.mkdir()
        docker_bin = fake_bin / "docker"
        docker_bin.write_text(STAND_IN_DOCKER, encoding="utf-8")
        docker_bin.chmod(0o755)
        rclone_bin = fake_bin / "rclone"
        rclone_bin.write_text(STAND_IN_RCLONE, encoding="utf-8")
        rclone_bin.chmod(0o755)
        if not (shutil.which("gpg") and shutil.which("gpg-agent")):
            gpg_bin = fake_bin / "gpg"
            gpg_bin.write_text(STAND_IN_GPG, encoding="utf-8")
            gpg_bin.chmod(0o755)

        self.env_name = "prod"
        self.tenant_site = f"demo.app.{release.load_brand()['BRAND_DOMAIN']}"
        self.identity_env_file = self.etc / self.env_name / "identity-sync.env"
        test_settings.fill_server(self.etc, self.env_name, press=False, offsite=True)
        self._write_identity_sync_env()

        pythonpath = os.pathsep.join(
            [
                str(REPO_ROOT / "identity" / "identity_sync"),
                str(REPO_ROOT / "libs" / "oidc_verify"),
            ]
        )
        self.environment = {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "FAKE_LOG": str(self.docker_log),
            "ATONOTA_ROOT": str(self.root),
            "ATONOTA_ETC": str(self.etc),
            "GNUPGHOME": str(self.gnupg_home),
            "STANDIN_STATE_FILE": str(self.state_file),
            "STANDIN_IDENTITY_VOLUME": str(self.identity_volume),
            "STANDIN_TENANT_SNAPSHOT": str(self.tenant_snapshot),
            "STANDIN_IDENTITY_ENV_FILE": str(self.identity_env_file),
            "STANDIN_OFFSITE_DIR": str(self.offsite_dir),
            "STANDIN_PYTHON": sys.executable,
            "STANDIN_PYTHONPATH": pythonpath,
        }
        self.recipient = self._generate_gpg_key()
        self._write_offsite_env(self.recipient)
        self.release_one = self._prepare_release(1)
        self.release_two = self._prepare_release(2)

        # Ensure an empty SQLite database exists before any backup runs.
        self.clock_now = float(int(time.time()))
        self._open_and_close_store()

    def _generate_gpg_key(self) -> str:
        test_cc_p176.run_tool(
            [
                "gpg",
                "--batch",
                "--passphrase",
                "",
                "--quick-gen-key",
                "Identity Ledger Backup <ledger@example.invalid>",
                "future-default",
                "default",
                "never",
            ],
            env=self.environment,
            check=True,
        )
        listing = test_cc_p176.run_tool(
            ["gpg", "--batch", "--with-colons", "--list-keys"],
            env=self.environment,
            check=True,
            text=True,
        ).stdout
        return next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))

    def _write_offsite_env(self, recipient: str) -> None:
        offsite_values = test_settings.filled("offsite")
        offsite_values["ATONOTA_OFFSITE_REMOTE"] = "offsite:atonota-test-bucket"
        if recipient:
            offsite_values["ATONOTA_IDENTITY_BACKUP_RECIPIENT"] = recipient
        test_settings.write_env(self.etc / self.env_name / "offsite.env", offsite_values)

    def _write_identity_sync_env(self) -> None:
        tenants_json = json.dumps(
            [{"name": TEAM_ALPHA, "base_url": self.targets.tenant_url, "organization": TEAM_ALPHA}],
            separators=(",", ":"),
        )
        env_values = {
            "IDENTITY_SYNC_KEYCLOAK_PUBLIC_URL": self.targets.keycloak_url,
            "IDENTITY_SYNC_KEYCLOAK_INTERNAL_URL": self.targets.keycloak_url,
            "IDENTITY_SYNC_REALM": REALM_NAME,
            "IDENTITY_SYNC_REALM_ID": REALM_ID,
            "IDENTITY_SYNC_CLIENT_ID": "identity-sync",
            "IDENTITY_SYNC_CLIENT_SECRET": self.client_credentials["identity-sync"],
            "IDENTITY_SYNC_ADMIN_SCOPE": ADMIN_SCOPE,
            "IDENTITY_SYNC_DIGEST_KEY": DIGEST_SECRET,
            "IDENTITY_SYNC_PRESS_URL": self.targets.press_url,
            "IDENTITY_SYNC_TENANTS": tenants_json,
            "IDENTITY_SYNC_WEBHOOK_SECRET": WEBHOOK_KEY,
            "IDENTITY_SYNC_EXECUTE_AZP": f"site-{TEAM_ALPHA}-service",
            "IDENTITY_SYNC_SESSION_AZP": f"site-{TEAM_ALPHA}-service",
            "IDENTITY_SYNC_PREVIEW_AZP": "press-invite-preview",
            "IDENTITY_SYNC_OPERATOR_AZP": "identity-sync-operator",
            "IDENTITY_SYNC_DELETION_AZP": "press-service",
            "IDENTITY_SYNC_TRIAL_AZP": "press-service",
            "IDENTITY_SYNC_TRIAL_REDIRECT_URI": "https://press.example.test/trial/devam/",
        }
        test_settings.write_env(self.identity_env_file, env_values)

    def _prepare_release(self, build_number: int) -> Path:
        release_id = f"backend-{build_number:012x}-b{build_number}"
        folder = self.root / self.env_name / "releases" / release_id
        (folder / "bin").mkdir(parents=True, exist_ok=True)
        for script_path in REMOTE.iterdir():
            if script_path.is_file():
                copied = folder / "bin" / script_path.name
                shutil.copy2(script_path, copied)
        (folder / "host.env").write_text(
            f"ATONOTA_ENV={self.env_name}\n"
            f"ATONOTA_TENANT_SITES={self.tenant_site}\n"
            "ATONOTA_TENANTLESS=0\n"
            "ATONOTA_PRESS_ENABLED=0\n"
            "ATONOTA_PRESS_HOST=press.example.test\n"
            "ATONOTA_REQUIRE_OFFSITE_BACKUP=1\n",
            encoding="utf-8",
        )
        (folder / "release.env").write_text("COMPOSE_PROFILES=\n", encoding="utf-8")
        (folder / "stack.yaml").write_text("services: {}\n", encoding="utf-8")
        (folder / "release.json").write_text(
            json.dumps(
                {
                    "release_id": release_id,
                    "components": {"tenant": {}, "keycloak": {}, "identity-sync": {}, "press": {}},
                }
            ),
            encoding="utf-8",
        )
        env_bin = self.root / self.env_name / "bin"
        env_bin.mkdir(parents=True, exist_ok=True)
        for script_path in REMOTE.iterdir():
            if script_path.is_file():
                shutil.copy2(script_path, env_bin / script_path.name)
        return folder

    def _settings_for_live_service(self) -> Settings:
        site_clients = frozenset({f"site-{TEAM_ALPHA}-service"})
        return Settings(
            keycloak_public_url=self.targets.keycloak_url,
            keycloak_internal_url=self.targets.keycloak_url,
            realm=REALM_NAME,
            client_id="identity-sync",
            client_secret=self.client_credentials["identity-sync"],
            press_url=self.targets.press_url,
            tenants=(Tenant(name=TEAM_ALPHA, base_url=self.targets.tenant_url, organization=TEAM_ALPHA),),
            webhook_secret=WEBHOOK_KEY,
            db_path=str(self.identity_volume / "identity_sync.sqlite3"),
            deletion_ledger_path=str(self.identity_volume / "deletion_ledger.jsonl"),
            admin_scope=ADMIN_SCOPE,
            digest_key=DIGEST_SECRET,
            http_timeout=5.0,
            realm_id=REALM_ID,
            execute_azp=site_clients,
            session_azp=site_clients,
            operator_azp=frozenset({"identity-sync-operator"}),
            preview_azp=frozenset({"press-invite-preview"}),
            deletion_azp=frozenset({"press-service"}),
            trial_azp=frozenset({"press-service"}),
        )

    def _open_and_close_store(self) -> None:
        app = build_app(self._settings_for_live_service(), clock=lambda: self.clock_now)
        app.close()

    def _delete_account_via_http(self, subject: str, deleted_unix: float) -> dict[str, object]:
        """Delete `subject` through the real `POST /v1/account-deletions` HTTP endpoint."""
        self.clock_now = deleted_unix
        settings_obj = self._settings_for_live_service()
        app = build_app(settings_obj, sleep=lambda _pause=0.0: None, clock=lambda: self.clock_now)

        def verify_token(bearer: str) -> dict[str, object]:
            caller = self.targets.issued_bearers.get(bearer)
            if caller is None or caller not in settings_obj.known_azp:
                raise TokenRejected("unauthorized_client")
            return {"azp": caller, "aud": "identity-sync"}

        httpd = make_server(app, verify_token, host="127.0.0.1", port=0, request_timeout=5.0, clock=lambda: self.clock_now)
        server_thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        server_thread.start()
        try:
            basic_raw = f"press-service:{self.client_credentials['press-service']}".encode("utf-8")
            basic_token = base64.b64encode(basic_raw).decode("ascii")
            parsed_kc = urlsplit(self.targets.keycloak_url)
            kc_conn = http.client.HTTPConnection("127.0.0.1", parsed_kc.port, timeout=5.0)
            try:
                kc_conn.request(
                    "POST",
                    f"{parsed_kc.path}/realms/{REALM_NAME}/protocol/openid-connect/token",
                    body=b"grant_type=client_credentials&scope=aud-identity-sync",
                    headers={
                        "Authorization": f"Basic {basic_token}",
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                )
                token_reply = json.loads(kc_conn.getresponse().read().decode("utf-8"))
                bearer = str(token_reply["access_token"])
            finally:
                kc_conn.close()

            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5.0)
            try:
                request_payload = json.dumps(
                    {
                        "issuer": settings_obj.issuer,
                        "subject": subject,
                        "reauthenticated_at": int(self.clock_now) - 5,
                    }
                ).encode("utf-8")
                conn.request(
                    "POST",
                    "/v1/account-deletions",
                    body=request_payload,
                    headers={"Authorization": f"Bearer {bearer}", "Content-Type": "application/json"},
                )
                response = conn.getresponse()
                body = json.loads(response.read().decode("utf-8"))
                self.assertEqual(response.status, 200, body)
                return body
            finally:
                conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            server_thread.join(5)
            app.close()

    def _run_remote_script(self, script_name: str, *arguments: str, **extra_env: str):
        return test_cc_p176.run_tool(
            [str(REMOTE / script_name), *arguments],
            env={**self.environment, **extra_env},
            text=True,
        )

    def _capture_snapshot(self, release_folder: Path | None = None) -> Path:
        chosen = self.release_one if release_folder is None else release_folder
        completed = self._run_remote_script("backup", self.env_name, str(chosen))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return Path(completed.stdout.strip().splitlines()[-1])

    def _stage_failed_migration_for_rollback(self, backup_folder: Path) -> str:
        env_base = self.root / self.env_name
        release_one_id = self.release_one.name
        release_two_id = self.release_two.name
        current_link = env_base / "backend-current"
        pending_link = env_base / "backend-pending"
        if current_link.is_symlink() or current_link.exists():
            current_link.unlink()
        if pending_link.is_symlink() or pending_link.exists():
            pending_link.unlink()
        current_link.symlink_to(f"releases/{release_one_id}")
        pending_link.symlink_to(f"releases/{release_two_id}")
        (self.release_two / "phase").write_text("migrating\n", encoding="utf-8")
        (self.release_two / "backup-before").write_text(f"{backup_folder}\n", encoding="utf-8")
        state = self.targets.read_state()
        state["maintenance_mode"] = "on"
        self.targets.write_state(state)
        return release_two_id

    def _docker_calls(self) -> list[str]:
        if not self.docker_log.is_file():
            return []
        return self.docker_log.read_text(encoding="utf-8").splitlines()

    def test_cc_p187_a_post_backup_deleted_account_is_redeleted_before_maintenance_ends(self) -> None:
        """CC-P187-A: account deleted after backup is deleted again before maintenance mode turns off."""
        self.targets.seed_account(EARLY_ACCOUNT_ID, "erken.uye@company-a.example.test", "Erken", "Uye")
        self.targets.seed_account(POST_BACKUP_ACCOUNT_ID, "sonra.silinen@company-a.example.test", "Sonra", "Silinen")
        self.targets.seed_account(ACTIVE_ACCOUNT_ID, "aktif.uye@company-a.example.test", "Aktif", "Uye")

        # Delete EARLY_ACCOUNT_ID two minutes BEFORE the backup timestamp.
        before_backup_unix = float(int(time.time()) - 120)
        early_reply = self._delete_account_via_http(EARLY_ACCOUNT_ID, before_backup_unix)
        self.assertEqual(early_reply["status"], "processed")

        # Take the older backup snapshot.
        backup_snapshot = self._capture_snapshot()

        # Verify the dated backup folder holds NO deletion ledger file.
        backup_files = [
            entry.relative_to(backup_snapshot).as_posix()
            for entry in backup_snapshot.rglob("*")
            if entry.is_file()
        ]
        self.assertFalse(any("ledger" in name for name in backup_files), backup_files)

        # Verify offsite storage has the encrypted deletion ledger in a separate folder, without plain text.
        offsite_env_dir = self.offsite_dir / "atonota-test-bucket" / self.env_name
        offsite_dated_files = [
            entry.name for entry in (offsite_env_dir / backup_snapshot.name).rglob("*") if entry.is_file()
        ]
        self.assertFalse(any("ledger" in name for name in offsite_dated_files), offsite_dated_files)
        offsite_ledger_dir = offsite_env_dir / "deletion-ledger"
        self.assertTrue(offsite_ledger_dir.is_dir())
        gpg_files = sorted(offsite_ledger_dir.glob("*-deletion-ledger.jsonl.gpg"))
        self.assertEqual(len(gpg_files), 1)
        ciphertext = gpg_files[0].read_bytes()
        for plain_marker in (EARLY_ACCOUNT_ID.encode("utf-8"), b'"deleted_at"', b'"subject"', b"company-a"):
            self.assertNotIn(plain_marker, ciphertext)
        decrypted_ledger = test_cc_p176.run_tool(
            ["gpg", "--batch", "--no-tty", "--quiet", "--decrypt", str(gpg_files[0])],
            env=self.environment,
            check=True,
            text=True,
        ).stdout
        self.assertIn(EARLY_ACCOUNT_ID, decrypted_ledger)
        self.assertNotIn("@", decrypted_ledger)

        # Delete POST_BACKUP_ACCOUNT_ID AFTER the backup was taken.
        after_backup_unix = float(int(time.time()) + 60)
        post_reply = self._delete_account_via_http(POST_BACKUP_ACCOUNT_ID, after_backup_unix)
        self.assertEqual(post_reply["status"], "processed")
        ledger_raw = (self.identity_volume / "deletion_ledger.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("@", ledger_raw)
        self.assertNotIn("sonra.silinen", ledger_raw)

        # Now roll back and restore backup_snapshot (where POST_BACKUP_ACCOUNT_ID was still alive!).
        failed_id = self._stage_failed_migration_for_rollback(backup_snapshot)
        self.docker_log.unlink(missing_ok=True)
        self.targets.mark_writes()

        rolled = self._run_remote_script(
            "rollback",
            self.env_name,
            "backend",
            "--failed",
            failed_id,
            "--restore-backup",
        )
        self.assertEqual(rolled.returncode, 0, rolled.stderr)

        # POST_BACKUP_ACCOUNT_ID was re-deleted WHILE maintenance mode was still "on"!
        self.assertEqual(self.targets.replayed_subjects, [POST_BACKUP_ACCOUNT_ID])
        self.assertEqual(self.targets.maintenance_modes_during_tenant_anonymize, ["on"])

        calls = self._docker_calls()
        replay_index = next(idx for idx, line in enumerate(calls) if "replay-deletions" in line)
        maintenance_off_index = next(idx for idx, line in enumerate(calls) if "set-maintenance-mode off" in line)
        self.assertLess(replay_index, maintenance_off_index)

        final_state = self.targets.read_state()
        self.assertEqual(final_state["maintenance_mode"], "off")
        self.assertNotIn(POST_BACKUP_ACCOUNT_ID, final_state["keycloak_users"])
        self.assertTrue(final_state["tenant_users"][POST_BACKUP_ACCOUNT_ID]["anonymized"])
        self.assertFalse(final_state["tenant_users"][POST_BACKUP_ACCOUNT_ID]["enabled"])
        self.assertTrue(final_state["press_users"][POST_BACKUP_ACCOUNT_ID]["anonymized"])
        self.assertFalse(final_state["press_users"][POST_BACKUP_ACCOUNT_ID]["enabled"])

        # Active user was never deleted and remains active everywhere.
        self.assertIn(ACTIVE_ACCOUNT_ID, final_state["keycloak_users"])
        self.assertTrue(final_state["tenant_users"][ACTIVE_ACCOUNT_ID]["enabled"])
        self.assertFalse(final_state["tenant_users"][ACTIVE_ACCOUNT_ID]["anonymized"])

    def test_cc_p187_a_missing_local_ledger_fetches_newest_encrypted_offsite_copy(self) -> None:
        """Disaster recovery: with no local ledger, restore fetches the newest offsite ledger copy."""
        self.targets.seed_account(EARLY_ACCOUNT_ID, "ilk.uye@company-a.example.test", "Ilk", "Uye")
        self.targets.seed_account(POST_BACKUP_ACCOUNT_ID, "ikinci.uye@company-a.example.test", "Ikinci", "Uye")

        self._delete_account_via_http(EARLY_ACCOUNT_ID, float(int(time.time()) - 120))
        first_snapshot = self._capture_snapshot()

        # Ensure the second backup gets a strictly newer UTC second stamp.
        time.sleep(1.1)
        self._delete_account_via_http(POST_BACKUP_ACCOUNT_ID, float(int(time.time()) + 30))
        second_snapshot = self._capture_snapshot()
        self.assertGreater(second_snapshot.name, first_snapshot.name)

        offsite_ledger_dir = self.offsite_dir / "atonota-test-bucket" / self.env_name / "deletion-ledger"
        self.assertEqual(len(list(offsite_ledger_dir.glob("*-deletion-ledger.jsonl.gpg"))), 2)

        # Simulate a fresh replacement server: wipe the local identity-sync volume completely.
        shutil.rmtree(self.identity_volume)
        self.identity_volume.mkdir(mode=0o700)
        self.assertFalse((self.identity_volume / "deletion_ledger.jsonl").exists())

        self.targets.mark_writes()
        restored = self._run_remote_script(
            "restore",
            self.env_name,
            str(self.release_one),
            str(first_snapshot),
        )
        self.assertEqual(restored.returncode, 0, restored.stderr)

        # Local ledger was restored from the newest encrypted offsite copy and replayed before maintenance closed.
        self.assertTrue((self.identity_volume / "deletion_ledger.jsonl").is_file())
        self.assertEqual(self.targets.replayed_subjects, [POST_BACKUP_ACCOUNT_ID])
        self.assertEqual(self.targets.maintenance_modes_during_tenant_anonymize, ["on"])
        final_state = self.targets.read_state()
        self.assertEqual(final_state["maintenance_mode"], "on")
        self.assertNotIn(POST_BACKUP_ACCOUNT_ID, final_state["keycloak_users"])
        self.assertTrue(final_state["tenant_users"][POST_BACKUP_ACCOUNT_ID]["anonymized"])

    def test_cc_p187_b_empty_ledger_finishes_restore_normally(self) -> None:
        """CC-P187-B: when the deletion ledger is empty, restore and rollback finish normally."""
        self.targets.seed_account(ACTIVE_ACCOUNT_ID, "aktif.kisi@company-a.example.test", "Aktif", "Kisi")
        backup_folder = self._capture_snapshot()
        self.assertFalse((self.identity_volume / "deletion_ledger.jsonl").exists())

        failed_id = self._stage_failed_migration_for_rollback(backup_folder)
        self.targets.mark_writes()

        rolled = self._run_remote_script(
            "rollback",
            self.env_name,
            "backend",
            "--failed",
            failed_id,
            "--restore-backup",
        )
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertEqual(self.targets.deletion_writes_since_mark, 0)
        final_state = self.targets.read_state()
        self.assertEqual(final_state["maintenance_mode"], "off")
        self.assertIn(ACTIVE_ACCOUNT_ID, final_state["keycloak_users"])
        self.assertTrue(final_state["tenant_users"][ACTIVE_ACCOUNT_ID]["enabled"])

    def test_cc_p187_c_failed_deletion_replay_keeps_maintenance_mode_on(self) -> None:
        """CC-P187-C: when replay-deletions fails, restore fails and maintenance mode remains on."""
        self.targets.seed_account(POST_BACKUP_ACCOUNT_ID, "hata.deneme@company-a.example.test", "Hata", "Deneme")
        backup_snapshot = self._capture_snapshot()

        self._delete_account_via_http(POST_BACKUP_ACCOUNT_ID, float(int(time.time()) + 60))
        failed_id = self._stage_failed_migration_for_rollback(backup_snapshot)
        self.docker_log.unlink(missing_ok=True)
        self.targets.fail_tenant_anonymize = True

        rolled = self._run_remote_script(
            "rollback",
            self.env_name,
            "backend",
            "--failed",
            failed_id,
            "--restore-backup",
        )
        self.assertNotEqual(rolled.returncode, 0)
        calls = self._docker_calls()
        self.assertTrue(any("replay-deletions" in line for line in calls), calls)
        self.assertFalse(any("set-maintenance-mode off" in line for line in calls), calls)
        self.assertEqual(self.targets.read_state()["maintenance_mode"], "on")

    def test_cc_p187_c_corrupted_ledger_fails_restore_and_keeps_maintenance_mode_on(self) -> None:
        """CC-P187-C: a damaged deletion ledger stops restore before maintenance mode turns off."""
        self.targets.seed_account(ACTIVE_ACCOUNT_ID, "saglam.uye@company-a.example.test", "Saglam", "Uye")
        backup_folder = self._capture_snapshot()
        (self.identity_volume / "deletion_ledger.jsonl").write_text('{"unexpected":"field"}\n', encoding="utf-8")

        failed_id = self._stage_failed_migration_for_rollback(backup_folder)
        self.docker_log.unlink(missing_ok=True)
        rolled = self._run_remote_script(
            "rollback",
            self.env_name,
            "backend",
            "--failed",
            failed_id,
            "--restore-backup",
        )
        self.assertNotEqual(rolled.returncode, 0)
        self.assertFalse(any("set-maintenance-mode off" in line for line in self._docker_calls()))
        self.assertEqual(self.targets.read_state()["maintenance_mode"], "on")


if __name__ == "__main__":
    unittest.main()
