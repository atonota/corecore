"""The Python lock must record the digest of the current project manifests (AJA-2478).

The code sits at the repository root (AJA-1587). scans.py hashes each manifest by its root
path, for example "apps/press_tr/pyproject.toml". This test does not import scans.py. It
rebuilds the same digest as scans.manifest_digest() on its own.
"""

import hashlib
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LOCK = REPO / "dev/security/requirements.txt"
def manifests():
    files = subprocess.check_output(["git", "ls-files", "-z"], cwd=REPO, text=True).split("\0")
    return sorted(path for path in files if Path(path).name == "pyproject.toml")


def digest(paths):
    manifest_hash = hashlib.sha256()
    for path in paths:
        manifest_hash.update(path.encode() + b"\0" + (REPO / path).read_bytes() + b"\0")
    return manifest_hash.hexdigest()


class LockManifestTest(unittest.TestCase):
    def test_lock_records_current_manifest_digest(self):
        paths = manifests()
        self.assertTrue(paths, "No tracked pyproject.toml files.")
        expected = f"# Manifest SHA256: {digest(paths)}"
        self.assertIn(expected, LOCK.read_text().splitlines(),
                      f"Python lock is stale. Run dev/security/compile-lock. The lock needs this line: {expected}")


if __name__ == "__main__":
    unittest.main()
