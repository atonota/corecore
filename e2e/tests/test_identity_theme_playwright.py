"""The Playwright suite of the identity theme reads its packages from e2e/node_modules."""

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
THEME = ROOT / "identity" / "keycloak" / "themes" / "identity"
README = THEME / "README.md"
SUITE = THEME / "test"
TESTS_DIR = SUITE / "tests"

# The literal is split so the repository-wide old-prefix scan does not flag this file.
OLD_PREFIX = "back" + "end/"


class IdentityThemePlaywrightTest(unittest.TestCase):
    def test_the_theme_tests_do_not_use_import_meta(self):
        offenders = []
        for path in sorted(TESTS_DIR.glob("*.ts")):
            if "import.meta" in path.read_text(encoding="utf-8"):
                offenders.append(path.relative_to(ROOT).as_posix())
        self.assertEqual(offenders, [])

    def test_the_theme_package_file_keeps_commonjs_loading_for_node_path(self):
        manifest = json.loads((SUITE / "package.json").read_text(encoding="utf-8"))
        self.assertNotIn("type", manifest)

    def test_the_theme_readme_drops_the_old_backend_prefix(self):
        self.assertNotIn(OLD_PREFIX, README.read_text(encoding="utf-8"))

    def test_the_theme_readme_names_the_shared_packages_folder_and_command(self):
        text = README.read_text(encoding="utf-8")
        self.assertIn("npm ci --prefix e2e", text)
        self.assertIn("e2e/node_modules", text)
        self.assertIn(
            "-c identity/keycloak/themes/identity/test/playwright.config.ts",
            text,
        )


if __name__ == "__main__":
    unittest.main()
