# SPDX-License-Identifier: MIT
import hashlib
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "upload_backup.py"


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
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), operation, str(source), str(destination)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_public_and_private_uploads_round_trip(self):
        result = self.run_cli("backup", self.site, self.backup)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(self.backup.stat().st_mode), 0o700)
        self.assertFalse((self.backup / "site_config.json").exists())
        for relative, payload in self.files.items():
            self.assertEqual((self.backup / relative).read_bytes(), payload)

        result = self.run_cli("restore", self.backup, self.restored)
        self.assertEqual(result.returncode, 0, result.stderr)
        for relative in self.files:
            original = hashlib.sha256((self.site / relative).read_bytes()).hexdigest()
            restored = hashlib.sha256((self.restored / relative).read_bytes()).hexdigest()
            self.assertEqual(restored, original, relative)

    def test_restore_preserves_existing_destination(self):
        result = self.run_cli("backup", self.site, self.backup)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.restored.mkdir()
        sentinel = self.restored / "keep"
        sentinel.write_bytes(b"original")
        result = self.run_cli("restore", self.backup, self.restored)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(set(self.restored.iterdir()), {sentinel})
        self.assertEqual(sentinel.read_bytes(), b"original")

    def test_backup_rejects_symlinks_and_removes_incomplete_copy(self):
        public_uploads = self.site / "public/files"
        public_uploads.chmod(0o555)
        self.addCleanup(public_uploads.chmod, 0o755)
        (self.site / "private/files/alias").symlink_to(self.site / "site_config.json")
        result = self.run_cli("backup", self.site, self.backup)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Symbolic link", result.stderr)
        self.assertFalse(self.backup.exists())
