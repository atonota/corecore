# SPDX-License-Identifier: MIT
"""Decision 0021, P10 (AJA-4514): a pull request that changes a Keycloak or Keycloakify version line
runs every theme test. bin/theme_version_change.py compares the version lines of the base commit with
the checked out tree and prints "full" or "standard". The CI theme job reads that word.

Each test builds a small Git repository with the watched files and makes one example change.
"""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "identity/keycloak/bin/theme_version_change.py"

KEYCLOAK_DOCKERFILE = "identity/keycloak/Dockerfile"
TEST_DOCKERFILE = "identity/keycloak/themes/identity/test/Dockerfile"
PACKAGE = "identity/keycloak/keycloakify/package.json"
LOCK = "identity/keycloak/keycloakify/package-lock.json"


def _package(version):
    return json.dumps({"name": "theme", "dependencies": {"keycloakify": version, "react": "19.3.1"}}, indent=2)


def _lock(version):
    return json.dumps({"packages": {"": {}, "node_modules/keycloakify": {"version": version}}}, indent=2)


FILES = {
    KEYCLOAK_DOCKERFILE: "# Keycloak image\nARG KEYCLOAK_VERSION=26.8.2\nFROM quay.io/keycloak/keycloak:${KEYCLOAK_VERSION}\n",
    TEST_DOCKERFILE: "FROM quay.io/keycloak/keycloak:26.8.2@sha256:" + "a" * 64 + " AS keycloak\n",
    PACKAGE: _package("11.16.4"),
    LOCK: _lock("11.16.4"),
    "README.md": "Theme notes.\n",
}


@unittest.skipIf(shutil.which("git") is None, "git is not installed")
class ThemeVersionChangeTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo)
        self._git("init", "-q", "-b", "main")
        for path, text in FILES.items():
            self._write(path, text)
        self._git("add", "-A")
        self._git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--no-gpg-sign",
                  "-m", "base")
        self.base = self._git("rev-parse", "HEAD").strip()

    def _git(self, *args):
        env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(self.repo),
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True,
                              env=env).stdout

    def _write(self, path, text):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def _scope(self, base=None):
        result = subprocess.run([sys.executable, "-I", str(SCRIPT), base or self.base, "--root", str(self.repo)],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip(), result.stderr

    def test_no_change_keeps_the_standard_scope(self):
        self.assertEqual(self._scope()[0], "standard")

    def test_unrelated_change_keeps_the_standard_scope(self):
        self._write("README.md", "Theme notes changed.\n")
        self._write(KEYCLOAK_DOCKERFILE, FILES[KEYCLOAK_DOCKERFILE].replace("# Keycloak image", "# Keycloak"))
        self.assertEqual(self._scope()[0], "standard")

    def test_keycloak_version_line_runs_every_theme_test(self):
        # The example change of the acceptance criterion: Keycloak 26.8.2 becomes 26.8.3.
        self._write(KEYCLOAK_DOCKERFILE, FILES[KEYCLOAK_DOCKERFILE].replace("26.8.2", "26.8.3"))
        scope, reason = self._scope()
        self.assertEqual(scope, "full")
        self.assertIn("26.8.2 -> 26.8.3", reason)

    def test_test_image_keycloak_line_runs_every_theme_test(self):
        self._write(TEST_DOCKERFILE, FILES[TEST_DOCKERFILE].replace("26.8.2", "26.9.0"))
        self.assertEqual(self._scope()[0], "full")

    def test_test_image_digest_change_runs_every_theme_test(self):
        self._write(TEST_DOCKERFILE, FILES[TEST_DOCKERFILE].replace("a" * 64, "b" * 64))
        self.assertEqual(self._scope()[0], "full")

    def test_keycloakify_version_line_runs_every_theme_test(self):
        # The example change for Keycloakify: 11.16.4 becomes 11.16.5.
        self._write(PACKAGE, _package("11.16.5"))
        scope, reason = self._scope()
        self.assertEqual(scope, "full")
        self.assertIn("11.16.4 -> 11.16.5", reason)

    def test_keycloakify_lock_resolution_runs_every_theme_test(self):
        self._write(LOCK, _lock("11.16.5"))
        self.assertEqual(self._scope()[0], "full")

    def test_committed_change_is_seen_too(self):
        self._write(PACKAGE, _package("11.17.0"))
        self._git("add", "-A")
        self._git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--no-gpg-sign",
                  "-m", "bump")
        self.assertEqual(self._scope()[0], "full")

    def test_unknown_base_runs_every_theme_test(self):
        # A push that opens a branch has an all zero "before" value. The safe answer is the full run.
        for base in ("0" * 40, "", "not-a-commit"):
            with self.subTest(base=base):
                scope, _ = self._scope(base=base or " ")
                self.assertEqual(scope, "full")

    def test_missing_version_line_runs_every_theme_test(self):
        # A version line that cannot be read must not look unchanged.
        self._write(KEYCLOAK_DOCKERFILE, "FROM quay.io/keycloak/keycloak:latest\n")
        self.assertEqual(self._scope()[0], "full")


class RealTreeTest(unittest.TestCase):
    def test_every_watched_file_has_a_version_line_today(self):
        sys.path.insert(0, str(SCRIPT.parent))
        try:
            module = __import__("theme_version_change")
        finally:
            sys.path.pop(0)
        versions = module.read_versions(lambda path: (ROOT / path).read_text(encoding="utf-8"))
        self.assertEqual(versions["keycloak"], "26.8.2")
        self.assertEqual(versions["keycloakify"], "11.16.4")
        self.assertEqual(versions["keycloakify-lock"], "11.16.4")
        self.assertRegex(versions["theme-test-image"], r"^26\.8\.2@sha256:[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
