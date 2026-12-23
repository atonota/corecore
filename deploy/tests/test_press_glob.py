# SPDX-License-Identifier: MIT
"""Press uses the signed-off lock for the source build and the installed library."""
from pathlib import Path
import importlib.util
import tempfile
import unittest

IMAGES = Path(__file__).resolve().parents[1] / "images"
SPEC = importlib.util.spec_from_file_location("build_semgrep", IMAGES / "build_semgrep.py")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


class PressGlobTests(unittest.TestCase):
    def test_wrong_source_fails_before_unpacking(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root / "source.tar.gz").write_bytes(b"different source")
            name = "press-requirements.lock.txt"
            (root / name).write_bytes((IMAGES / name).read_bytes())
            with self.assertRaisesRegex(ValueError, "does not match"):
                builder.prepare(root, root)
            self.assertFalse((root / "semgrep-1.79.0").exists())

    def test_matching_versions_and_build(self):
        text = (IMAGES / "press.Dockerfile").read_text()
        for pin in (IMAGES / "press-semgrep.txt").read_text().splitlines():
            self.assertIn(pin + " ", (IMAGES / "press-requirements.lock.txt").read_text())
        self.assertIn("semgrep-1.79.0+press.1-", text)
        self.assertIn("glob.GLOBSTAR|glob.DOTGLOB", text)
        self.assertNotIn("semgrep", (IMAGES / "press-pip-check.allowed").read_text())
