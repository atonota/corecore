# SPDX-License-Identifier: MIT
"""CC-43: preserve the last intact backup copy when a subsequent backup write fails."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "backup_export.py"
SPEC = importlib.util.spec_from_file_location("backup_export", SOURCE)
backup_export = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = backup_export
SPEC.loader.exec_module(backup_export)


class InterruptibleWriter:
    """Write archive bytes in chunks and optionally stop partway through."""

    def __init__(self, *, stop_after_bytes: int | None = None, silent_stop: bool = False):
        self.stop_after_bytes = stop_after_bytes
        self.silent_stop = silent_stop
        self.written_destinations: list[Path] = []

    def write(self, payload: bytes, destination: Path) -> int:
        self.written_destinations.append(destination)
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        written = 0
        with os.fdopen(fd, "wb") as stream:
            if self.stop_after_bytes is not None:
                partial = payload[: self.stop_after_bytes]
                stream.write(partial)
                stream.flush()
                written = len(partial)
                if self.silent_stop:
                    return written
                raise OSError("Archive stream interrupted midway")
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
            return len(payload)


class FakePressStorageOpener:
    """Simulate Press metadata and encrypted object storage without network calls."""

    def __init__(self, payload: bytes):
        self.payload = payload
        self.interrupt_part: str | None = None

    def open(self, request, timeout):
        del timeout
        if "/press.api.site.backups?" in request.full_url:
            entries = []
            for name in ("export-first", "export-interrupted"):
                entry = {
                    "name": name,
                    "status": "Success",
                    "offsite": 1,
                    "with_files": 1,
                }
                for part in backup_export.PARTS:
                    entry[part + "_size"] = str(len(self.payload))
                    entry["remote_" + part + "_file"] = f"{name}-{part}"
                entries.append(entry)
            return io.BytesIO(json.dumps({"message": entries}).encode("utf-8"))
        if "/press.api.site.get_backup_link?" in request.full_url:
            for part in backup_export.PARTS:
                if f"file={part}" in request.full_url:
                    address = f"https://storage.example.test/{part}.gpg"
                    return io.BytesIO(json.dumps({"message": address}).encode("utf-8"))
        if self.interrupt_part and self.interrupt_part in request.full_url:
            return io.BytesIO(self.payload[:4])
        return io.BytesIO(self.payload)


class SafeBackupArchiveTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.repository_path = self.root / "trial-repository"
        self.writer = InterruptibleWriter()
        self.initial_records = [
            {"doctype": "Note", "name": "NOTE-001", "title": "First intact record"},
            {"doctype": "Note", "name": "NOTE-002", "title": "Second intact record"},
        ]
        code, _, stderr = self.call_cli(
            "archive",
            "--repository",
            str(self.repository_path),
            "--backup",
            "initial-copy",
            "--records",
            str(self.write_records_file("initial.json", self.initial_records)),
        )
        self.assertEqual(code, 0, stderr)

    def write_records_file(self, filename: str, records: list[dict[str, str]]) -> Path:
        path = self.root / filename
        path.write_text(json.dumps(records), encoding="utf-8")
        return path

    def call_cli(self, *arguments: str, opener=None) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = backup_export.main(
                list(arguments),
                writer=self.writer,
                opener=opener,
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cc_43_a_complete_archive_updates_latest_and_reads_record_count(self):
        fresh_records = [
            {"doctype": "Note", "name": f"NOTE-{index:03d}", "title": f"Record {index}"}
            for index in range(1, 6)
        ]
        records_file = self.write_records_file("complete.json", fresh_records)

        create_code, create_stdout, create_stderr = self.call_cli(
            "archive",
            "--repository",
            str(self.repository_path),
            "--backup",
            "complete-copy",
            "--records",
            str(records_file),
        )
        self.assertEqual(create_code, 0, create_stderr)
        created = json.loads(create_stdout)
        self.assertEqual(created["backup"], "complete-copy")
        self.assertEqual(created["record_count"], 5)

        initial_archive = self.repository_path / "archives" / "initial-copy.tar.gz"
        complete_archive = self.repository_path / "archives" / "complete-copy.tar.gz"
        self.assertTrue(initial_archive.is_file())
        self.assertTrue(complete_archive.is_file())
        self.assertNotEqual(initial_archive.resolve(), complete_archive.resolve())

        open_code, open_stdout, open_stderr = self.call_cli(
            "latest",
            "--repository",
            str(self.repository_path),
        )
        self.assertEqual(open_code, 0, open_stderr)
        opened = json.loads(open_stdout)
        self.assertEqual(opened["backup"], "complete-copy")
        self.assertEqual(opened["record_count"], 5)
        self.assertEqual(opened["records"], fresh_records)

    def test_cc_43_b_interrupted_write_preserves_last_good_copy_and_hides_partial_archive(self):
        intact_archive = self.repository_path / "archives" / "initial-copy.tar.gz"
        digest_before = hashlib.sha256(intact_archive.read_bytes()).hexdigest()

        next_records = [
            {"doctype": "Note", "name": f"NOTE-{index:03d}", "title": f"Pending {index}"}
            for index in range(1, 8)
        ]
        records_file = self.write_records_file("interrupted.json", next_records)
        self.writer.stop_after_bytes = 24

        failed_code, _, failed_stderr = self.call_cli(
            "archive",
            "--repository",
            str(self.repository_path),
            "--backup",
            "interrupted-copy",
            "--records",
            str(records_file),
        )
        self.assertEqual(failed_code, 1)
        self.assertNotIn("Traceback", failed_stderr)

        digest_after = hashlib.sha256(intact_archive.read_bytes()).hexdigest()
        self.assertEqual(digest_after, digest_before)

        open_code, open_stdout, open_stderr = self.call_cli(
            "latest",
            "--repository",
            str(self.repository_path),
        )
        self.assertEqual(open_code, 0, open_stderr)
        opened = json.loads(open_stdout)
        self.assertEqual(opened["backup"], "initial-copy")
        self.assertEqual(opened["record_count"], 2)
        self.assertEqual(opened["records"], self.initial_records)

        partial_archive = self.repository_path / "archives" / "interrupted-copy.tar.gz"
        self.assertFalse(partial_archive.exists())
        staging_leftovers = list(self.repository_path.glob(".staging-*"))
        self.assertEqual(staging_leftovers, [])

        repository = backup_export.BackupRepository(self.repository_path, writer=self.writer)
        self.assertEqual(repository.list_archives(), ["initial-copy"])
        with self.assertRaises(backup_export.ExportError):
            repository.open_archive("interrupted-copy")

    def test_silently_truncated_write_fails_verification_and_keeps_last_good_copy(self):
        self.writer.stop_after_bytes = 32
        self.writer.silent_stop = True
        records_file = self.write_records_file(
            "truncated.json",
            [{"doctype": "Note", "name": "NOTE-099", "title": "Truncated"}],
        )

        failed_code, _, _ = self.call_cli(
            "archive",
            "--repository",
            str(self.repository_path),
            "--backup",
            "truncated-copy",
            "--records",
            str(records_file),
        )
        self.assertEqual(failed_code, 1)

        open_code, open_stdout, _ = self.call_cli(
            "latest",
            "--repository",
            str(self.repository_path),
        )
        self.assertEqual(open_code, 0)
        opened = json.loads(open_stdout)
        self.assertEqual(opened["backup"], "initial-copy")
        self.assertEqual(opened["record_count"], 2)
        self.assertFalse((self.repository_path / "archives" / "truncated-copy.tar.gz").exists())

    def test_interrupted_encrypted_download_to_repository_keeps_previous_export(self):
        export_repository = self.root / "export-repository"
        credential = self.root / "credential"
        credential.write_text("synthetic-key:synthetic-secret", encoding="utf-8")
        credential.chmod(0o600)
        passphrase = self.root / "passphrase"
        passphrase.write_text("synthetic-passphrase", encoding="utf-8")
        passphrase.chmod(0o600)
        payload = b"\x8csynthetic encrypted archive part"
        opener = FakePressStorageOpener(payload)

        with patch.object(backup_export, "verify_backup_encryption"):
            first_code, _, first_stderr = self.call_cli(
                "download",
                "--press-url",
                "https://press.example.test",
                "--storage-origin",
                "https://storage.example.test",
                "--credential-file",
                str(credential),
                "--passphrase-file",
                str(passphrase),
                "--site",
                "tenant.example.test",
                "--backup",
                "export-first",
                "--repository",
                str(export_repository),
                opener=opener,
            )
            self.assertEqual(first_code, 0, first_stderr)

            opener.interrupt_part = "private.gpg"
            second_code, _, _ = self.call_cli(
                "download",
                "--press-url",
                "https://press.example.test",
                "--storage-origin",
                "https://storage.example.test",
                "--credential-file",
                str(credential),
                "--passphrase-file",
                str(passphrase),
                "--site",
                "tenant.example.test",
                "--backup",
                "export-interrupted",
                "--repository",
                str(export_repository),
                opener=opener,
            )
            self.assertEqual(second_code, 1)

        latest_code, latest_stdout, latest_stderr = self.call_cli(
            "latest",
            "--repository",
            str(export_repository),
        )
        self.assertEqual(latest_code, 0, latest_stderr)
        latest_summary = json.loads(latest_stdout)
        self.assertEqual(latest_summary["backup"], "export-first")
        self.assertEqual(
            set(latest_summary["parts"]),
            {"database.gpg", "public.gpg", "private.gpg"},
        )
        self.assertFalse((export_repository / "exports" / "export-interrupted").exists())

    def test_duplicate_identifier_is_refused_and_retention_policy_is_unchanged(self):
        duplicate_records = self.write_records_file(
            "duplicate.json",
            [{"doctype": "Note", "name": "NOTE-500", "title": "Attempted overwrite"}],
        )
        duplicate_code, _, _ = self.call_cli(
            "archive",
            "--repository",
            str(self.repository_path),
            "--backup",
            "initial-copy",
            "--records",
            str(duplicate_records),
        )
        self.assertEqual(duplicate_code, 1)

        open_code, open_stdout, _ = self.call_cli(
            "latest",
            "--repository",
            str(self.repository_path),
        )
        self.assertEqual(open_code, 0)
        self.assertEqual(json.loads(open_stdout)["record_count"], 2)
        self.assertEqual(backup_export.RETENTION_MONTHS, 6)
        self.assertEqual(
            backup_export.retention_until(datetime(2026, 8, 31, 9, 30, tzinfo=UTC)),
            datetime(2027, 2, 28, 9, 30, tzinfo=UTC),
        )

    def test_failed_integrity_verification_rejects_archive_and_preserves_latest(self):
        class RejectingVerifier(backup_export.ArchiveVerifier):
            def verify(self, archive_path: Path, *, expected_name: str | None = None):
                del archive_path, expected_name
                raise backup_export.ExportError("Simulated checksum mismatch")

        repository = backup_export.BackupRepository(
            self.repository_path,
            writer=self.writer,
            verifier=RejectingVerifier(),
        )
        with self.assertRaises(backup_export.ExportError):
            repository.create_archive(
                "rejected-copy",
                [{"doctype": "Note", "name": "NOTE-777", "title": "Rejected"}],
            )
        self.assertFalse(
            (self.repository_path / "archives" / "rejected-copy.tar.gz").exists()
        )
        intact_repository = backup_export.BackupRepository(self.repository_path)
        opened = intact_repository.open_latest()
        self.assertEqual(opened["backup"], "initial-copy")
        self.assertEqual(opened["record_count"], 2)

    def test_unsafe_identifiers_and_empty_repository_fail_closed(self):
        records_file = self.write_records_file(
            "unsafe.json",
            [{"doctype": "Note", "name": "NOTE-888", "title": "Unsafe"}],
        )
        for bad_identifier in ("../escape", ".hidden", "nested/path", "two..dots"):
            with self.subTest(identifier=bad_identifier):
                bad_code, _, _ = self.call_cli(
                    "archive",
                    "--repository",
                    str(self.repository_path),
                    "--backup",
                    bad_identifier,
                    "--records",
                    str(records_file),
                )
                self.assertEqual(bad_code, 1)

        empty_code, _, _ = self.call_cli(
            "latest",
            "--repository",
            str(self.root / "empty-repository"),
        )
        self.assertEqual(empty_code, 1)


if __name__ == "__main__":
    unittest.main()
