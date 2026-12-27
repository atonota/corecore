# SPDX-License-Identifier: MIT
"""Run backup entry points locally and evaluate missing series with Prometheus."""

import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest

import test_remote

DEPLOY = Path(__file__).resolve().parents[1]
RULES = DEPLOY / "monitoring/prometheus/alerts.rules.json"


class BackupMetrics(unittest.TestCase):
    run_script = test_remote.RemoteScripts.run_script

    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="cc-p188-")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.release = self.root / "prod/backend-current"
        self.release.mkdir(parents=True)
        self.collector = self.root / "collector"
        (self.release / "release.json").write_text('{"release_id":"trial"}')
        (self.release / "release.env").touch()
        (self.release / "host.env").write_text(
            "ATONOTA_ENV=prod\nATONOTA_TENANTLESS=1\nATONOTA_TENANT_SITES=\nATONOTA_PRESS_ENABLED=0\n"
        )
        (self.release.parent / "offsite.env").write_text(
            "ATONOTA_OFFSITE_REMOTE=trial:bucket\n"
            f"ATONOTA_IDENTITY_BACKUP_RECIPIENT={'a' * 40}\n"
            f"ATONOTA_TEXTFILE_COLLECTOR_DIR={self.collector}\n"
        )
        for name, body in {
            "docker": "printf dump",
            "gpg": 'while [ "$1" != --output ]; do shift; done\ncat > "$2"',
            "rclone": '[ "$1" != "$FAIL" ]',
        }.items():
            program = self.root / name
            program.write_text("#!/bin/sh\n" + body + "\n")
            program.chmod(0o700)

    def backup(self, script="backup", failure=""):
        arguments = [str(self.release)] if script == "backup" else []
        self.environment = {"PATH": f"{self.root}:{os.environ['PATH']}"}
        backup_process = self.run_script(
            DEPLOY / "remote" / script, "prod", *arguments,
            ATONOTA_ROOT=str(self.root), ATONOTA_ETC=str(self.root), FAIL=failure,
        )
        if failure:
            self.assertNotEqual(backup_process.returncode, 0)
        else:
            self.assertEqual(backup_process.returncode, 0, backup_process.stderr)
            self.assertTrue(Path(backup_process.stdout.strip()).is_dir())

    def assert_metric(self, name, start):
        path = self.collector / f"{name}_prod.prom"
        prefix = f'platform_{name}_last_success_timestamp_seconds{{env="prod"}} '
        body = path.read_text()
        self.assertTrue(body.startswith(prefix), body)
        self.assertIn(int(body[len(prefix):]), range(start, int(time.time()) + 1))
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)

    def test_success_updates_local_and_checked_copy(self):
        start = int(time.time())
        self.backup()
        self.assert_metric("backup", start)
        self.assert_metric("offsite_backup", start)

    def test_local_only_does_not_publish_offsite_success(self):
        (self.release.parent / "offsite.env").unlink()
        with (self.release / "host.env").open("a") as settings:
            settings.write(f"ATONOTA_REQUIRE_OFFSITE_BACKUP=0\nATONOTA_TEXTFILE_COLLECTOR_DIR={self.collector}\n")
        start = int(time.time())
        self.backup()
        self.assert_metric("backup", start)
        self.assertEqual(list(self.collector.iterdir()), [self.collector / "backup_prod.prom"])

    def test_failed_copy_or_check_preserves_offsite_timestamp(self):
        self.collector.mkdir()
        path = self.collector / "offsite_backup_prod.prom"
        previous = 'platform_offsite_backup_last_success_timestamp_seconds{env="prod"} 1\n'
        path.write_text(previous)
        for failure in ("copy", "check"):
            with self.subTest(failure=failure):
                self.backup(failure=failure)
                self.assertEqual(path.read_text(), previous)

    def test_identity_requires_verified_copy(self):
        self.backup("identity-backup", "check")
        self.assertFalse(list(self.collector.glob("*.prom")))
        start = int(time.time())
        self.backup("identity-backup")
        self.assert_metric("identity_backup", start)


class BackupAlerts(unittest.TestCase):
    run_script = test_remote.RemoteScripts.run_script

    @unittest.skipUnless(shutil.which("promtool"), "promtool is not installed")
    def test_missing_series_fire_even_when_another_environment_reports(self):
        cases = [{
            "promql_expr_test": [{
                "expr": 'ALERTS{alertname="IdentityBackupMissing",alertstate="firing"}',
                "eval_time": "0m",
                "exp_samples": [{
                    "labels": 'ALERTS{alertname="IdentityBackupMissing",alertstate="firing",severity="critical"}',
                    "value": 1,
                }],
            }],
        }]
        for metric, alert, environments in (
            ("backup", "BackupMetricAbsent", ["alpha", "beta", "rc", "prod"]),
            ("offsite_backup", "OffsiteBackupMetricAbsent", ["rc", "prod"]),
        ):
            for present in ([], ["prod"]):
                cases.append({
                    "input_series": [
                        {"series": f'platform_{metric}_last_success_timestamp_seconds{{env="{env}"}}',
                         "values": "1"} for env in present
                    ],
                    "promql_expr_test": [{
                        "expr": f'ALERTS{{alertname="{alert}",alertstate="firing"}}',
                        "eval_time": "0m",
                        "exp_samples": [
                            {"labels": f'ALERTS{{alertname="{alert}",alertstate="firing",env="{env}",severity="critical"}}',
                             "value": 1} for env in environments if env not in present
                        ],
                    }],
                })
        with tempfile.TemporaryDirectory() as directory:
            spec = Path(directory) / "test.json"
            spec.write_text(json.dumps({"rule_files": [str(RULES)], "tests": cases}))
            self.environment = {"PATH": os.environ["PATH"]}
            check = self.run_script(shutil.which("promtool"), "test", "rules", str(spec))
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
