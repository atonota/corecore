# SPDX-License-Identifier: MIT
"""Tests for dev/upload_backup.py.

Calls main() in this process so the test suite starts no subprocess.
"""

import contextlib
import hashlib
import importlib.util
import io
import stat
import tempfile
import types
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "upload_backup.py"


def load_backup_tool():
    spec = importlib.util.spec_from_file_location("upload_backup", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BACKUP_TOOL = load_backup_tool()


class UploadBackupTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.site = self.root / "test.localhost"
        self.backup = self.root / "local-backup"
        self.restored = self.root / "restored"
        self.files = {
            Path("public/files/örnek.txt"): b"public upload",
            Path("private/files/nested/upload.bin"): b"\x00\xffprivate upload",
        }
        for relative, payload in self.files.items():
            path = self.site / relative
            path.parent.mkdir(parents=True)
            path.write_bytes(payload)
        (self.site / "site_config.json").write_text("excluded")

    def run_cli(self, operation, source, destination):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                returncode = BACKUP_TOOL.main([operation, str(source), str(destination)])
            except SystemExit as exit_signal:
                returncode = exit_signal.code if isinstance(exit_signal.code, int) else 1
        return types.SimpleNamespace(
            returncode=returncode, stdout=stdout.getvalue(), stderr=stderr.getvalue()
        )

    def test_public_and_private_uploads_round_trip(self):
        backup_run = self.run_cli("backup", self.site, self.backup)
        self.assertEqual(backup_run.returncode, 0, backup_run.stderr)
        self.assertEqual(stat.S_IMODE(self.backup.stat().st_mode), 0o700)
        self.assertFalse((self.backup / "site_config.json").exists())
        for relative, payload in self.files.items():
            self.assertEqual((self.backup / relative).read_bytes(), payload)

        restore_run = self.run_cli("restore", self.backup, self.restored)
        self.assertEqual(restore_run.returncode, 0, restore_run.stderr)
        for relative in self.files:
            original = hashlib.sha256((self.site / relative).read_bytes()).hexdigest()
            restored = hashlib.sha256((self.restored / relative).read_bytes()).hexdigest()
            self.assertEqual(restored, original, relative)

    def test_corrupt_or_missing_backup_never_completes_restore(self):
        self.assertEqual(self.run_cli("backup", self.site, self.backup).returncode, 0)
        target = self.backup / next(iter(self.files))
        target.write_bytes(b"changed")
        for state in ("changed", "deleted"):
            if state == "deleted":
                target.unlink()
            self.assertNotEqual(self.run_cli("restore", self.backup, self.restored).returncode, 0)
            self.assertFalse(self.restored.exists())

    def test_legacy_marker_keeps_source_and_refuses_unverified_restore(self):
        self.assertEqual(self.run_cli("backup", self.site, self.backup).returncode, 0)
        marker = self.backup / BACKUP_TOOL.COMPLETE
        marker.write_bytes(b"")
        failed = self.run_cli("restore", self.backup, self.restored)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("Legacy backup", failed.stderr)
        self.assertFalse(self.restored.exists())
        for relative, payload in self.files.items():
            self.assertEqual((self.backup / relative).read_bytes(), payload)

    def test_case_collision_never_overwrites_an_existing_copy(self):
        from unittest.mock import patch

        first = self.site / "public/files/A.txt"
        first.write_bytes(b"first")
        second = self.site / "public/files/a.txt"
        paths = [first, second]
        if not second.exists():
            second.write_bytes(b"second")
        original = Path.open

        def case_insensitive_open(path, *args, **kwargs):
            if path.name == "a.txt" and args == ("xb",):
                path = path.with_name("A.txt")
            return original(path, *args, **kwargs)

        with (
            patch.object(Path, "iterdir", return_value=iter(paths)),
            patch.object(Path, "open", case_insensitive_open),
            self.assertRaises(FileExistsError),
        ):
            BACKUP_TOOL.copy_tree(first.parent, self.backup, {}, Path("public/files"))
        self.assertEqual((self.backup / "A.txt").read_bytes(), b"first")

    def test_restore_preserves_existing_destination(self):
        backup_run = self.run_cli("backup", self.site, self.backup)
        self.assertEqual(backup_run.returncode, 0, backup_run.stderr)
        self.restored.mkdir()
        sentinel = self.restored / "keep"
        sentinel.write_bytes(b"original")
        restore_run = self.run_cli("restore", self.backup, self.restored)
        self.assertNotEqual(restore_run.returncode, 0)
        self.assertEqual(set(self.restored.iterdir()), {sentinel})
        self.assertEqual(sentinel.read_bytes(), b"original")

    def test_backup_rejects_symlinks_and_removes_incomplete_copy(self):
        public_uploads = self.site / "public/files"
        public_uploads.chmod(0o555)
        self.addCleanup(public_uploads.chmod, 0o755)
        (self.site / "private/files/alias").symlink_to(self.site / "site_config.json")
        backup_run = self.run_cli("backup", self.site, self.backup)
        self.assertNotEqual(backup_run.returncode, 0)
        self.assertIn("Symbolic link", backup_run.stderr)
        self.assertFalse(self.backup.exists())
