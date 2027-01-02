# SPDX-License-Identifier: MIT
"""CC-P534 (SIZE-CC-42): account console theme CSS is split by responsibility and stays within 999 lines."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT_DIR = ROOT / "identity" / "keycloak" / "themes" / "identity" / "account"
THEME_PROPERTIES = ACCOUNT_DIR / "theme.properties"
BASELINE_PATH = ROOT / "dev" / "ai_readiness" / "file_length_baseline.json"
LINE_LIMIT = 999

EXPECTED_STYLES = (
    "css/identity-account.css",
    "css/identity-account-components.css",
    "css/identity-account-interaction.css",
)


def count_lines(content: bytes) -> int:
    """Count lines like dev/ai_readiness/file_length.py."""
    return content.count(b"\n") + (1 if content and not content.endswith(b"\n") else 0)


def parse_theme_styles(theme_properties_path: Path) -> list[str]:
    """Read the space-separated 'styles' property the way Keycloak's index.ftl splits it."""
    for raw_line in theme_properties_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        property_name, property_setting = line.split("=", 1)
        if property_name.strip() == "styles":
            return [entry for entry in property_setting.strip().split(" ") if entry]
    return []


def validate_account_theme_styles(account_dir: Path, limit: int = LINE_LIMIT) -> list[tuple[str, int]]:
    """Resolve every stylesheet declared in theme.properties and enforce the line ceiling."""
    styles = parse_theme_styles(account_dir / "theme.properties")
    if not styles:
        raise ValueError("theme.properties declares no styles")
    if styles[0] != "css/identity-account.css":
        raise ValueError("css/identity-account.css must remain the first stylesheet")
    resources_dir = account_dir / "resources"
    measured: list[tuple[str, int]] = []
    for relative in styles:
        target = resources_dir / relative
        if not target.is_file():
            raise FileNotFoundError(f"Missing stylesheet declared in theme.properties: {relative}")
        lines = count_lines(target.read_bytes())
        if lines > limit:
            raise ValueError(f"{relative} has {lines} lines, exceeding the {limit}-line limit")
        measured.append((relative, lines))
    on_disk = sorted(
        path.relative_to(resources_dir).as_posix()
        for path in (resources_dir / "css").glob("*.css")
    )
    if sorted(styles) != on_disk:
        raise ValueError(f"Declared styles {styles} do not match css directory files {on_disk}")
    return measured


def strip_comments(css: str) -> str:
    return re.sub(r"/\*[\s\S]*?\*/", "", css)


class IdentityAccountCssSplitTests(unittest.TestCase):
    def test_theme_properties_loads_split_stylesheets_under_line_limit(self):
        measured = validate_account_theme_styles(ACCOUNT_DIR)
        styles = parse_theme_styles(THEME_PROPERTIES)
        self.assertEqual(tuple(styles), EXPECTED_STYLES)
        for relative, line_count in measured:
            with self.subTest(stylesheet=relative):
                self.assertGreater(line_count, 0)
                self.assertLessEqual(line_count, LINE_LIMIT)
        baseline_files = json.loads(BASELINE_PATH.read_text(encoding="utf-8")).get("files", {})
        self.assertNotIn(
            "identity/keycloak/themes/identity/account/resources/css/identity-account.css",
            baseline_files,
        )

    def test_each_stylesheet_owns_its_responsibility_and_preserves_invariants(self):
        resources = ACCOUNT_DIR / "resources"
        shell_css = (resources / "css/identity-account.css").read_text(encoding="utf-8")
        components_css = (resources / "css/identity-account-components.css").read_text(encoding="utf-8")
        interaction_css = (resources / "css/identity-account-interaction.css").read_text(encoding="utf-8")

        # 1. Foundation and console shell remain in identity-account.css.
        for marker in ("@font-face", "/* tokens:start */", "/* tokens:end */", ".pf-v5-c-masthead", ".pf-v5-c-nav"):
            self.assertIn(marker, shell_css)
        for moved in (".pf-v5-c-form-control", ".at-account-deletion", "@media (forced-colors: active)"):
            self.assertNotIn(moved, shell_css)

        # 2. Controls, content views and account deletion footer live in identity-account-components.css.
        for marker in (
            ".pf-v5-c-button.pf-m-primary",
            ".pf-v5-c-form-control",
            ".pf-v5-c-expandable-section__toggle",
            ".pf-v5-c-menu-toggle.pf-m-typeahead",
            ".pf-v5-c-data-list",
            "table.pf-v5-c-table",
            ".pf-v5-c-alert",
            ".pf-v5-c-modal-box",
            ".at-account-deletion",
        ):
            self.assertIn(marker, components_css)
        self.assertNotIn("/* tokens:start */", components_css)
        self.assertNotIn("@media (forced-colors: active)", components_css)

        # 3. Keyboard focus and motion overrides live in identity-account-interaction.css.
        for marker in (
            'html[data-at-focus="keyboard"]',
            "@media (forced-colors: active)",
            "outline: 2px solid CanvasText;",
            "@media (prefers-reduced-motion: reduce)",
            "transition-duration: var(--at-motion-duration-instant) !important;",
        ):
            self.assertIn(marker, interaction_css)
        self.assertNotIn("/* tokens:start */", interaction_css)

        # 4. Combined cascade in theme.properties load order preserves all style invariants.
        combined = "\n".join(
            (resources / relative).read_text(encoding="utf-8")
            for relative in parse_theme_styles(THEME_PROPERTIES)
        )
        body = strip_comments(combined)
        self.assertEqual(body.count("{"), body.count("}"))
        self.assertEqual(re.findall(r"transition\s*:\s*all", body), [])
        self.assertEqual(re.findall(r":focus-within", body), [])
        self.assertEqual(re.findall(r"box-shadow\s*:[^;]*inset[^;]*;", body), [])
        outlines = [
            match.strip()
            for match in re.findall(r"outline\s*:[^;]+;", body)
            if not re.match(r"outline\s*:\s*(0|none)\s*;$", match.strip())
        ]
        self.assertEqual(outlines, ["outline: 2px solid CanvasText;"])

    def test_size_cc_42_isolated_sample_validates_split_and_line_ceiling(self):
        with tempfile.TemporaryDirectory(prefix="size_cc_42_") as temp_dir:
            sample = Path(temp_dir) / "account"
            css_dir = sample / "resources" / "css"
            css_dir.mkdir(parents=True)

            # Single 1138-line file exceeds the 999-line limit.
            (sample / "theme.properties").write_text("styles=css/identity-account.css\n", encoding="utf-8")
            (css_dir / "identity-account.css").write_text(
                ":root { --sample-gap: 4px; }\n" * 1138,
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "1138 lines"):
                validate_account_theme_styles(sample)

            # Missing second stylesheet declared in theme.properties is rejected.
            (sample / "theme.properties").write_text(
                "styles=css/identity-account.css css/identity-account-components.css\n",
                encoding="utf-8",
            )
            (css_dir / "identity-account.css").write_text(":root { --sample-gap: 4px; }\n" * 40, encoding="utf-8")
            with self.assertRaises(FileNotFoundError):
                validate_account_theme_styles(sample)

            # Responsibility-split stylesheets within 999 lines pass in declared order.
            (css_dir / "identity-account-components.css").write_text(
                ".sample-card { padding: var(--sample-gap); }\n" * 50,
                encoding="utf-8",
            )
            self.assertEqual(
                validate_account_theme_styles(sample),
                [("css/identity-account.css", 40), ("css/identity-account-components.css", 50)],
            )


if __name__ == "__main__":
    unittest.main()
