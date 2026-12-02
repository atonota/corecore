"""The two Playwright suites of platform_core read their packages from e2e/node_modules."""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core" / "platform_core"
READMES = (
    APP / "identity" / "tests" / "e2e" / "README.md",
    APP / "shell" / "browser_tests" / "README.md",
)
EXACT_VERSION = re.compile(r"\d+\.\d+\.\d+")

# The literal is split so the repository-wide old-prefix scan does not flag this file.
OLD_PREFIX = "back" + "end/"


class PlatformPlaywrightTest(unittest.TestCase):
    def test_the_package_file_pins_the_axe_package_to_an_exact_version(self):
        package = json.loads((ROOT / "e2e" / "package.json").read_text(encoding="utf-8"))
        version = package["devDependencies"].get("@axe-core/playwright", "")
        self.assertRegex(version, rf"\A{EXACT_VERSION.pattern}\Z")

    def test_the_readme_files_drop_the_old_backend_prefix(self):
        for readme in READMES:
            with self.subTest(readme=readme.relative_to(ROOT).as_posix()):
                self.assertNotIn(OLD_PREFIX, readme.read_text(encoding="utf-8"))

    def test_the_readme_files_name_the_packages_folder(self):
        for readme in READMES:
            with self.subTest(readme=readme.relative_to(ROOT).as_posix()):
                self.assertIn("e2e/node_modules", readme.read_text(encoding="utf-8"))

    def test_the_identity_readme_names_the_setting_the_code_reads(self):
        source = (APP / "identity" / "site_settings.py").read_text(encoding="utf-8")
        key = re.search(r'frappe\.conf\.get\("(identity_[a-z_]+_only)"\)', source).group(1)
        text = READMES[0].read_text(encoding="utf-8")
        self.assertIn(f"{key}=1", text)
        self.assertIn(f"{key}=0", text)
        self.assertNotIn("kimlik_yalniz_keycloak", text)


if __name__ == "__main__":
    unittest.main()
