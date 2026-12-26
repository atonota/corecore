# SPDX-License-Identifier: MIT
"""CC-P178: continuous encrypted MariaDB binary log shipping, point-in-time recovery and stall alert.

Exercises the product through its CLI entry point (`binlog_backup.main`), its constructor-injected
OOP services (`BinlogShipper`, `PointInTimeRecoveryDrill`, `BinlogAlertEvaluator`,
`LocalOffsiteStorage`) and the server script (`deploy/remote/binlog-backup`).

CC-P178-A: write one record before a target hour and one record after it, ship encrypted binary logs
to offsite storage, and recover to that target hour. Only the earlier record remains.
CC-P178-B: stop binary log shipping for more than 1 hour. The `BinlogBackupStalled` alert rule fires.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import unittest
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEPLOY))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import binlog_backup  # noqa: E402
import test_remote  # noqa: E402

INITIAL_TIME = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)
BEFORE_TIME = datetime(2026, 12, 25, 13, 15, 0, tzinfo=UTC)
TARGET_HOUR = datetime(2026, 12, 25, 14, 0, 0, tzinfo=UTC)
AFTER_TIME = datetime(2026, 12, 25, 14, 45, 0, tzinfo=UTC)


class ManualClock:
    """Deterministic UTC clock service passed into constructors."""

    def __init__(self, start: datetime = INITIAL_TIME) -> None:
        self._now = start

    def __call__(self) -> datetime:
        return self._now

    def set(self, moment: datetime) -> None:
        self._now = moment.astimezone(UTC)

    def advance(self, **kwargs: int) -> datetime:
        self._now = self._now + timedelta(**kwargs)
        return self._now


class StandInOpenPgpEncryptor:
    """Stand-in OpenPGP symmetric encryptor producing binary tag-3 session-key packets."""

    # Binary OpenPGP old-format tag 3 (Symmetric-Key Encrypted Session Key): 0x80 | (3 << 2) = 0x8C.
    HEADER = b"\x8c\x0d\x04\x09\x03\x02"

    def __init__(self, key_material: bytes | None = None, *, broken: bool = False) -> None:
        self._key_material = key_material if key_material is not None else hashlib.sha256(b"cc-p178").digest()
        self.broken = broken
        self.encrypt_calls = 0
        self.decrypt_calls = 0

    def _stream(self, nonce: bytes, length: int) -> bytes:
        blocks = bytearray()
        counter = 0
        while len(blocks) < length:
            block = hashlib.sha256(self._key_material + nonce + struct.pack(">I", counter)).digest()
            blocks.extend(block)
            counter += 1
        return bytes(blocks[:length])

    def encrypt(self, plaintext: bytes) -> bytes:
        self.encrypt_calls += 1
        if self.broken:
            raise binlog_backup.BinlogBackupError("Simulated GPG encryption failure")
        nonce = hashlib.sha256(struct.pack(">I", self.encrypt_calls) + plaintext).digest()[:16]
        keystream = self._stream(nonce, len(plaintext))
        masked = bytes(left ^ right for left, right in zip(plaintext, keystream))
        mac = hmac.new(self._key_material, self.HEADER + nonce + masked, hashlib.sha256).digest()
        return self.HEADER + nonce + mac + masked

    def decrypt(self, ciphertext: bytes) -> bytes:
        self.decrypt_calls += 1
        binlog_backup.require_encrypted_openpgp_header(ciphertext)
        prefix_len = len(self.HEADER) + 16 + 32
        if len(ciphertext) < prefix_len or not ciphertext.startswith(self.HEADER):
            raise binlog_backup.BinlogBackupError("OpenPGP ciphertext header is invalid")
        nonce = ciphertext[len(self.HEADER) : len(self.HEADER) + 16]
        mac = ciphertext[len(self.HEADER) + 16 : prefix_len]
        masked = ciphertext[prefix_len:]
        expected_mac = hmac.new(self._key_material, self.HEADER + nonce + masked, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected_mac):
            raise binlog_backup.BinlogBackupError("OpenPGP integrity check failed")
        keystream = self._stream(nonce, len(masked))
        return bytes(left ^ right for left, right in zip(masked, keystream))


@dataclass(frozen=True)
class _BinlogEvent:
    position: int
    next_position: int
    timestamp: datetime
    body: str


class StandInMariaDbTrialDatabase:
    """In-memory stand-in for `tenant-db` with row-format binary log rotation and `--stop-datetime` replay."""

    MAGIC = b"\xfebin"

    def __init__(self, clock: ManualClock) -> None:
        self._clock = clock
        self._database_exists = False
        self._rows: list[tuple[int, str, str]] = []
        self._next_id = 1
        self._base_snapshot: list[tuple[int, str, str]] | None = None
        self._base_position: tuple[str, int] | None = None
        self._logs: dict[str, list[_BinlogEvent]] = {"mysql-bin.000001": []}
        self._active_log = "mysql-bin.000001"
        self._active_pos = 4

    def current_time(self) -> datetime:
        return self._clock()

    def setup_trial_schema(self) -> None:
        self._database_exists = True
        self._rows = []
        self._next_id = 1

    def capture_logical_dump(self) -> tuple[str, int]:
        if not self._database_exists:
            raise binlog_backup.BinlogBackupError("Trial database does not exist")
        self._base_snapshot = list(self._rows)
        self._base_position = (self._active_log, self._active_pos)
        return self._base_position

    def write_record(self, body: str, recorded_at: datetime) -> None:
        if not self._database_exists:
            raise binlog_backup.BinlogBackupError("Trial database does not exist")
        stamp = recorded_at.astimezone(UTC)
        row = (self._next_id, body, stamp.strftime("%Y-%m-%d %H:%M:%S"))
        self._next_id += 1
        self._rows.append(row)
        encoded = json.dumps({"body": body, "ts": stamp.isoformat()}).encode("utf-8")
        next_pos = self._active_pos + len(encoded)
        self._logs[self._active_log].append(
            _BinlogEvent(
                position=self._active_pos,
                next_position=next_pos,
                timestamp=stamp,
                body=body,
            )
        )
        self._active_pos = next_pos

    def rotate_and_list_logs(self) -> list[str]:
        index = int(self._active_log.split(".")[1]) + 1
        next_log = f"mysql-bin.{index:06d}"
        self._logs[next_log] = []
        self._active_log = next_log
        self._active_pos = 4
        return sorted(self._logs)

    def read_binary_log(self, log_name: str) -> bytes:
        if log_name not in self._logs:
            raise binlog_backup.BinlogBackupError(f"Missing binary log {log_name}")
        events = [
            {
                "position": event.position,
                "next_position": event.next_position,
                "timestamp": event.timestamp.isoformat(),
                "body": event.body,
            }
            for event in self._logs[log_name]
        ]
        payload = json.dumps({"log": log_name, "events": events}, sort_keys=True).encode("utf-8")
        return self.MAGIC + payload

    def drop_database(self) -> None:
        self._database_exists = False
        self._rows = []

    def restore_and_replay_until(
        self,
        *,
        start_pos: int,
        stop_datetime: datetime,
        binary_logs: list[tuple[str, bytes]],
    ) -> None:
        if self._base_snapshot is None or self._base_position is None:
            raise binlog_backup.BinlogBackupError("Base backup is missing")
        cutoff = stop_datetime.astimezone(UTC)
        self._database_exists = True
        self._rows = list(self._base_snapshot)
        self._next_id = len(self._rows) + 1
        first_file = self._base_position[0]
        stopped = False
        for index, (log_name, raw_bytes) in enumerate(binary_logs):
            if not raw_bytes.startswith(self.MAGIC):
                raise binlog_backup.BinlogBackupError("Invalid MariaDB binary log magic header")
            parsed = json.loads(raw_bytes[len(self.MAGIC) :].decode("utf-8"))
            if parsed.get("log") != log_name:
                raise binlog_backup.BinlogBackupError("Binary log name mismatch during replay")
            for event in parsed["events"]:
                if index == 0 and log_name == first_file and int(event["position"]) < start_pos:
                    continue
                event_time = datetime.fromisoformat(event["timestamp"]).astimezone(UTC)
                if event_time >= cutoff:
                    stopped = True
                    break
                self._rows.append(
                    (self._next_id, str(event["body"]), event_time.strftime("%Y-%m-%d %H:%M:%S"))
                )
                self._next_id += 1
            if stopped:
                break

    def list_records(self) -> list[str]:
        if not self._database_exists:
            raise binlog_backup.BinlogBackupError("Trial database is absent")
        return [body for _row_id, body, _recorded_at in sorted(self._rows)]


class ContinuousBinlogCopyTests(unittest.TestCase):
    run_script = test_remote.RemoteScripts.run_script

    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory(prefix="cc-p178-")
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.state_dir = self.root / "state"
        self.offsite_dir = self.root / "offsite"
        self.clock = ManualClock(INITIAL_TIME)
        self.database = StandInMariaDbTrialDatabase(self.clock)
        self.encryptor = StandInOpenPgpEncryptor()
        self.storage = binlog_backup.LocalOffsiteStorage(self.offsite_dir)
        self.shipper = binlog_backup.BinlogShipper(
            database=self.database,
            encryptor=self.encryptor,
            storage=self.storage,
            state_dir=self.state_dir,
            clock=self.clock,
        )

    def call_cli(self, *argv: str, drill: binlog_backup.PointInTimeRecoveryDrill | None = None):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = binlog_backup.main(
                list(argv),
                clock=self.clock,
                drill_service=drill,
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_tenant_db_enables_row_binary_logging_in_stack(self) -> None:
        config = binlog_backup.stack_binlog_settings(DEPLOY / "compose" / "stack.yaml")
        self.assertTrue(config["image"].startswith("mariadb:11.8.9@sha256:"))
        flags = config["command"]
        self.assertIn("--log-bin=mysql-bin", flags)
        self.assertIn("--binlog-format=ROW", flags)
        self.assertIn("--server-id=1", flags)
        self.assertTrue(
            any(flag.startswith("--binlog-expire-logs-seconds=") for flag in flags),
            flags,
        )

    def test_cc_p178_a_point_in_time_recovery_returns_only_record_before_target_hour(self) -> None:
        drill = binlog_backup.PointInTimeRecoveryDrill(
            database=self.database,
            shipper=self.shipper,
            encryptor=self.encryptor,
            storage=self.storage,
            clock=self.clock,
        )
        result_path = self.root / "cc-p178-a-result.json"

        code, _stdout, stderr = self.call_cli(
            "drill",
            "--env",
            "cc-p178",
            "--before-time",
            BEFORE_TIME.isoformat(),
            "--target-time",
            TARGET_HOUR.isoformat(),
            "--after-time",
            AFTER_TIME.isoformat(),
            "--before-record",
            "kayit-once-1315",
            "--after-record",
            "kayit-sonra-1445",
            "--result",
            str(result_path),
            drill=drill,
        )

        self.assertEqual(code, 0, stderr)
        report = json.loads(result_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "pass", report)
        self.assertEqual(report["env"], "cc-p178")
        self.assertEqual(report["target_time"], "2026-12-25T14:00:00+00:00")
        self.assertEqual(report["records_before_loss"], ["kayit-once-1315", "kayit-sonra-1445"])
        self.assertEqual(report["restored_records"], ["kayit-once-1315"])
        self.assertNotIn("kayit-sonra-1445", report["restored_records"])

        stored_objects = self.storage.list_objects("cc-p178/binlog")
        self.assertGreaterEqual(len(stored_objects), 2)
        for key in stored_objects:
            self.assertTrue(key.endswith(".gpg"), key)
            ciphertext = self.storage.download(key)
            binlog_backup.require_encrypted_openpgp_header(ciphertext)
            self.assertNotIn(b"kayit-once-1315", ciphertext)
            self.assertNotIn(b"kayit-sonra-1445", ciphertext)

    def test_cc_p178_b_shipping_stopped_over_one_hour_triggers_alert(self) -> None:
        self.clock.set(datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC))
        self.database.setup_trial_schema()
        self.database.write_record("heartbeat-1000", self.clock())
        shipped = self.shipper.ship("cc-p178")
        metric_file = Path(shipped["metric_file"])
        self.assertTrue(metric_file.is_file())

        # Within 1 hour (30m and exact 60m): no alert fires.
        for minutes in (30, 60):
            self.clock.set(datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC) + timedelta(minutes=minutes))
            ok_result = self.root / f"alert-{minutes}m.json"
            code, _out, err = self.call_cli(
                "check-alert",
                "--env",
                "cc-p178",
                "--metric-file",
                str(metric_file),
                "--result",
                str(ok_result),
            )
            self.assertEqual(code, 0, err)
            evaluation = json.loads(ok_result.read_text(encoding="utf-8"))
            self.assertFalse(evaluation["firing"], evaluation)

        # Stopped for more than 1 hour (3601 seconds and 2 hours): BinlogBackupStalled fires.
        for extra_seconds in (3601, 7200):
            self.clock.set(
                datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC) + timedelta(seconds=extra_seconds)
            )
            fired_result = self.root / f"alert-{extra_seconds}s.json"
            code, _out, err = self.call_cli(
                "check-alert",
                "--env",
                "cc-p178",
                "--metric-file",
                str(metric_file),
                "--result",
                str(fired_result),
            )
            self.assertEqual(code, 1, err)
            evaluation = json.loads(fired_result.read_text(encoding="utf-8"))
            self.assertTrue(evaluation["firing"], evaluation)
            self.assertEqual(evaluation["alert"], "BinlogBackupStalled")
            self.assertEqual(evaluation["severity"], "critical")
            self.assertEqual(evaluation["threshold_seconds"], 3600)
            self.assertEqual(evaluation["age_seconds"], extra_seconds)
            self.assertIn("cc-p178", evaluation["summary"])
            self.assertEqual(evaluation["runbook_url"], "deploy/runbooks/alerts.md#binlogbackupstalled")

    def test_cc_p178_b_failed_shipping_does_not_advance_timestamp_or_silence_alert(self) -> None:
        self.clock.set(datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC))
        self.database.setup_trial_schema()
        shipped = self.shipper.ship("cc-p178")
        metric_file = Path(shipped["metric_file"])

        # Advance 70 minutes (> 1 hour), then fail during encryption.
        self.clock.advance(minutes=70)
        self.encryptor.broken = True
        with self.assertRaises(binlog_backup.BinlogBackupError):
            self.shipper.ship("cc-p178")

        evaluator = binlog_backup.BinlogAlertEvaluator(clock=self.clock)
        status = evaluator.evaluate_metric_file(metric_file, env="cc-p178")
        self.assertTrue(status["firing"])
        self.assertEqual(status["age_seconds"], 70 * 60)

    def test_tampered_or_unencrypted_offsite_binlog_fails_closed(self) -> None:
        class PlaintextEncryptor:
            def encrypt(self, plaintext: bytes) -> bytes:
                return plaintext

            def decrypt(self, ciphertext: bytes) -> bytes:
                return ciphertext

        unsafe_shipper = binlog_backup.BinlogShipper(
            database=self.database,
            encryptor=PlaintextEncryptor(),
            storage=self.storage,
            state_dir=self.root / "unsafe-state",
            clock=self.clock,
        )
        with self.assertRaises(binlog_backup.BinlogBackupError):
            unsafe_shipper.ship("cc-p178")
        self.assertEqual(self.storage.list_objects("cc-p178/binlog"), [])

        # Valid ship followed by ciphertext tampering in offsite storage must fail decryption.
        self.shipper.ship("cc-p178")
        key = self.storage.list_objects("cc-p178/binlog")[0]
        stored_file = self.offsite_dir / key
        stored_file.chmod(0o600)
        corrupted = bytearray(stored_file.read_bytes())
        corrupted[-1] ^= 0xFF
        stored_file.write_bytes(bytes(corrupted))
        with self.assertRaises(binlog_backup.BinlogBackupError):
            self.encryptor.decrypt(self.storage.download(key))

    def test_remote_binlog_backup_encrypts_verifies_and_records_metric(self) -> None:
        script_source = DEPLOY / "remote" / "binlog-backup"
        self.assertTrue(script_source.is_file(), "missing deploy/remote/binlog-backup")
        text = script_source.read_text(encoding="utf-8")
        steps = [text.index(term) for term in ("FLUSH BINARY LOGS", "--encrypt", "rclone copy", "rclone check")]
        self.assertEqual(steps, sorted(steps))

        for failure, expected_trace in (
            ("missing-remote", ""),
            ("encrypt", "encrypt"),
            ("verify", "encryptcopycheck"),
            ("", "encryptcopycheck"),
        ):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                script = root / "binlog-backup"
                shutil.copy2(script_source, script)
                collector = root / "textfile"
                (root / "common.sh").write_text(
                    'check_env_name() { test "$1" = prod; }\n'
                    'tenantless() { return 1; }\n'
                    'load_host_env() { . "$1"; }\n'
                    'fail() { printf "%s\\n" "$*" >&2; exit 1; }\n'
                    'stack() {\n'
                    '  case "$*" in\n'
                    '    *"SHOW BINARY LOGS"*) printf "mysql-bin.000001\\t512\\nmysql-bin.000002\\t128\\n" ;;\n'
                    '    *"/var/lib/mysql/mysql-bin.000001"*) printf "raw-binlog-bytes" ;;\n'
                    '    *) exit 1 ;;\n'
                    '  esac\n'
                    '}\n',
                    encoding="utf-8",
                )
                release_dir = root / "prod" / "backend-current"
                release_dir.mkdir(parents=True)
                (release_dir / "host.env").touch()
                remote = "" if failure == "missing-remote" else "offsite:bucket"
                (release_dir.parent / "offsite.env").write_text(
                    f"export ATONOTA_OFFSITE_REMOTE={remote}\n"
                    f"export ATONOTA_BINLOG_BACKUP_RECIPIENT={'b' * 40}\n"
                    f"export ATONOTA_TEXTFILE_COLLECTOR_DIR={collector}\n",
                    encoding="utf-8",
                )
                programs = {
                    "gpg": (
                        'printf encrypt >> "$TRACE"\n'
                        '[ "$FAILURE" != encrypt ] || exit 1\n'
                        'while [ "$1" != --output ]; do shift; done\n'
                        'out="$2"\n'
                        'cat >/dev/null\n'
                        'printf "ciphertext\\n" > "$out"\n'
                    ),
                    "rclone": (
                        'printf %s "$1" >> "$TRACE"\n'
                        'if [ "$1" = copy ]; then\n'
                        '  grep -qx "ciphertext" "$3/mysql-bin.000001.gpg" || exit 1\n'
                        'fi\n'
                        '[ "$1:$FAILURE" != check:verify ]\n'
                    ),
                }
                for name, body in programs.items():
                    program = root / name
                    program.write_text("#!/bin/sh\n" + body, encoding="utf-8")
                    program.chmod(0o700)
                trace = root / "trace"
                trace.touch()
                self.environment = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}")
                completed = self.run_script(
                    script,
                    "prod",
                    ATONOTA_ROOT=str(root),
                    ATONOTA_ETC=str(root),
                    TRACE=str(trace),
                    FAILURE=failure,
                )
                self.assertEqual(completed.returncode == 0, not failure, completed.stderr)
                self.assertEqual(trace.read_text(encoding="utf-8"), expected_trace)
                metric_path = collector / "binlog_backup_prod.prom"
                if not failure:
                    self.assertTrue(metric_path.is_file())
                    self.assertRegex(
                        metric_path.read_text(encoding="utf-8"),
                        re.compile(r'platform_binlog_backup_last_success_timestamp_seconds\{env="prod"\} \d+'),
                    )
                    # Running a second time with no newly sealed log skips re-uploading mysql-bin.000001.
                    trace.write_text("", encoding="utf-8")
                    second = self.run_script(
                        script,
                        "prod",
                        ATONOTA_ROOT=str(root),
                        ATONOTA_ETC=str(root),
                        TRACE=str(trace),
                        FAILURE="",
                    )
                    self.assertEqual(second.returncode, 0, second.stderr)
                    self.assertEqual(trace.read_text(encoding="utf-8"), "")
                else:
                    self.assertFalse(metric_path.exists())

    def test_no_scheduled_job_or_timer_is_configured(self) -> None:
        host_timers = list((DEPLOY / "host").glob("*binlog*.timer"))
        self.assertEqual(host_timers, [])


if __name__ == "__main__":
    unittest.main()
