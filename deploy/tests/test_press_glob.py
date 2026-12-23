"""Press uses the signed-off lock for the source build and the installed library."""
from pathlib import Path
import importlib.util
import tempfile
import unittest
from unittest.mock import patch

IMAGES = Path(__file__).resolve().parents[1] / "images"
SPEC = importlib.util.spec_from_file_location("build_semgrep", IMAGES / "build_semgrep.py")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


class PressGlobTests(unittest.TestCase):
    def test_wrong_source_fails_before_unpacking(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(builder.urllib.request, "urlopen") as request:
            request.return_value.__enter__.return_value.read.return_value = b"different source"
            with self.assertRaisesRegex(ValueError, "does not match"):
                builder.build(IMAGES, Path(temp), Path(temp))
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_matching_versions_and_build(self):
        text = (IMAGES / "press.Dockerfile").read_text()
        for pin in (IMAGES / "press-semgrep.txt").read_text().splitlines():
            self.assertIn(pin + " ", (IMAGES / "press-requirements.lock.txt").read_text())
        self.assertIn("semgrep-1.79.0+press.1-", text)
        self.assertIn("glob.GLOBSTAR|glob.DOTGLOB", text)
        self.assertNotIn("semgrep", (IMAGES / "press-pip-check.allowed").read_text())
