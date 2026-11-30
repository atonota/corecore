"""Shared design tokens: the panel and the sign-in themes read one file (AJA-4518, decision note AJA-4517).

The panel repository (atonota/corecore-web) owns `design/shared/tokens.json`. This repository keeps a
byte-for-byte copy in the same path. `design/shared/build-css.mjs` writes the token section of every
target CSS file from that copy. These tests keep the copy, the record and the CSS files in step.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SHARED = ROOT / "design" / "shared"
TOKENS = SHARED / "tokens.json"
SOURCE = SHARED / "SOURCE.json"
PUBLIC = ROOT / "apps" / "platform_core" / "platform_core" / "public"
KEYCLOAK_LOGIN = ROOT / "identity" / "keycloak" / "themes" / "atonota" / "login" / "resources" / "css" / "atonota.css"
KEYCLOAK_ACCOUNT = (
	ROOT / "identity" / "keycloak" / "themes" / "atonota" / "account" / "resources" / "css" / "atonota-account.css"
)
FRAPPE_LOGIN = PUBLIC / "identity" / "login.css"
FRAPPE_PANEL = PUBLIC / "panel" / "panel.bundle.css"
NOTICES = ROOT / "identity" / "atonota_login" / "THIRD-PARTY-NOTICES.md"
RECORD = ROOT / "PROJECT-RECORD.md"
DEBT_ROW = "`BORC(mvp)`: Giriş sayfası ve panel tasarım tokenlarını ayrı tutar"
NODE = shutil.which("node")


def token_block(path: Path) -> str:
	css = path.read_text(encoding="utf-8")
	start = css.index("/* tokens:start */")
	end = css.index("/* tokens:end */")
	return css[start:end]


def declared(block: str, name: str) -> list[str]:
	"""Every value given to one custom property inside a block, comments removed."""
	block = re.sub(r"/\*.*?\*/", "", block, flags=re.DOTALL)
	return [" ".join(found.split()) for found in re.findall(rf"{re.escape(name)}:\s*([^;]+);", block)]


def first_rule(block: str, selector: str) -> str:
	start = block.index(selector + " {")
	return block[start : block.index("}", start)]


class SharedCopyTests(unittest.TestCase):
	def test_copy_and_record_exist(self):
		self.assertTrue(TOKENS.is_file(), TOKENS)
		self.assertTrue(SOURCE.is_file(), SOURCE)

	def test_record_digest_matches_copy(self):
		record = json.loads(SOURCE.read_text(encoding="utf-8"))
		self.assertEqual(record["repository"], "atonota/corecore-web")
		self.assertEqual(record["file"], "design/shared/tokens.json")
		self.assertRegex(record["commit"], r"^[0-9a-f]{40}$")
		self.assertEqual(record["sha256"], hashlib.sha256(TOKENS.read_bytes()).hexdigest())

	def test_copy_has_the_agreed_format(self):
		tokens = json.loads(TOKENS.read_text(encoding="utf-8"))
		self.assertEqual(tokens["schema"], "shared-tokens/v1")
		self.assertEqual(set(tokens), {"schema", "source", "light", "dark", "coarse", "reducedMotion"})


@unittest.skipUnless(NODE, "node is not installed")
class GeneratedSectionTests(unittest.TestCase):
	def run_node(self, script: str, *extra: str) -> subprocess.CompletedProcess[str]:
		return subprocess.run(
			[NODE, str(SHARED / script), "--check", *extra],
			cwd=ROOT, capture_output=True, text=True, timeout=60, check=False,
		)

	def test_sync_check_passes(self):
		sync_run = self.run_node("sync.mjs")
		self.assertEqual(sync_run.returncode, 0, sync_run.stderr + sync_run.stdout)

	def test_sync_rejects_a_source_that_is_not_the_panel_repository(self):
		# This repository is not the panel repository. Its commit must never be recorded as the source.
		sync_run = self.run_node("sync.mjs", "--source", str(ROOT))
		self.assertNotEqual(sync_run.returncode, 0, sync_run.stdout)
		self.assertIn("atonota/corecore-web", sync_run.stderr)

	def test_every_token_section_is_generated_from_the_copy(self):
		build_run = self.run_node("build-css.mjs")
		self.assertEqual(build_run.returncode, 0, build_run.stderr + build_run.stdout)


class SameValueOnBothSidesTests(unittest.TestCase):
	"""The panel value in the copy and the value in each theme are the same."""

	@classmethod
	def setUpClass(cls):
		cls.tokens = json.loads(TOKENS.read_text(encoding="utf-8"))

	def test_keycloak_themes_carry_the_shared_values(self):
		light = self.tokens["light"]
		self.assertEqual(light["color-primary"], "#00aacc")
		self.assertEqual(light["focus-indicator-size"], "2px")
		self.assertTrue(light["font-ui"].startswith("'Outfit Variable', Outfit,"))
		for path in (KEYCLOAK_LOGIN, KEYCLOAK_ACCOUNT):
			root = first_rule(token_block(path), ":root")
			with self.subTest(path=path.name):
				self.assertEqual(declared(root, "--at-color-primary"), [light["color-primary"]])
				self.assertEqual(declared(root, "--at-focus-indicator-size"), [light["focus-indicator-size"]])
				self.assertEqual(declared(root, "--at-font-ui"), [light["font-ui"]])
				self.assertEqual(declared(root, "--at-color-link"), [light["color-link"]])
				dark = first_rule(token_block(path), ":root.pf-v5-theme-dark")
				self.assertEqual(declared(dark, "--at-color-link"), [self.tokens["dark"]["color-link"]])

	def test_frappe_login_page_reads_the_shared_values(self):
		root = first_rule(token_block(FRAPPE_LOGIN), ":root")
		light = self.tokens["light"]
		self.assertEqual(declared(root, "--fs-accent"), [light["primary-bg"]])
		self.assertEqual(declared(root, "--fs-focus"), [light["focus-indicator-color"]])
		self.assertEqual(declared(root, "--fs-focus-width"), [light["focus-indicator-size"]])
		self.assertEqual(declared(root, "--fs-font"), [light["font-ui"]])

	def test_frappe_panel_reads_the_shared_values(self):
		root = first_rule(token_block(FRAPPE_PANEL), "html:where(.platform-shell-panel):root")
		light = self.tokens["light"]
		self.assertEqual(declared(root, "--panel-link"), [light["color-link"]])
		self.assertEqual(declared(root, "--panel-focus-width"), [light["focus-indicator-size"]])
		self.assertEqual(declared(root, "--panel-font"), [light["font-ui"]])

	def test_no_hand_written_copy_outside_the_section(self):
		for path in (FRAPPE_LOGIN, FRAPPE_PANEL):
			css = path.read_text(encoding="utf-8")
			outside = css[: css.index("/* tokens:start */")] + css[css.index("/* tokens:end */") :]
			outside = re.sub(r"/\*.*?\*/", "", outside, flags=re.DOTALL)
			with self.subTest(path=path.name):
				self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", outside), [])


class DebtClosedTests(unittest.TestCase):
	def test_login_page_uses_the_panel_font_folder(self):
		css = FRAPPE_LOGIN.read_text(encoding="utf-8")
		self.assertNotIn("/assets/platform_core/identity/fonts/", css)
		self.assertIn("/assets/platform_core/panel/fonts/outfit-latin-wght-normal.woff2", css)
		self.assertFalse((PUBLIC / "identity" / "fonts").exists())
		self.assertIn("apps/platform_core/platform_core/public/panel/fonts/", NOTICES.read_text(encoding="utf-8"))

	def test_marker_is_gone_from_the_code(self):
		self.assertNotIn("BORC(mvp)", FRAPPE_LOGIN.read_text(encoding="utf-8"))

	def test_debt_row_moved_to_the_closed_section(self):
		record = RECORD.read_text(encoding="utf-8")
		table = record[record.index("## Teknik borç") : record.index("### Kapanan teknik borç")]
		closed = record[record.index("### Kapanan teknik borç") :]
		self.assertNotIn(DEBT_ROW, table)
		self.assertIn("Giriş sayfası ve panel tek token dosyasını kullanır", closed)


if __name__ == "__main__":
	unittest.main()
