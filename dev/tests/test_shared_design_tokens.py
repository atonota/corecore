"""Shared design tokens: the panel and the sign-in themes read one file (AJA-4518, decision note AJA-4517).

The panel repository (atonota/corecore-web) owns `design/shared/tokens.json`. This repository keeps a
byte-for-byte copy in the same path. `design/shared/build-css.mjs` writes the token section of every
target CSS file from that copy. These tests keep the copy, the record and the CSS files in step.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SHARED = ROOT / "design" / "shared"
TOKENS = SHARED / "tokens.json"
SOURCE = SHARED / "SOURCE.json"
PUBLIC = ROOT / "apps" / "platform_core" / "platform_core" / "public"
KEYCLOAK_LOGIN = ROOT / "identity" / "keycloak" / "themes" / "identity" / "login" / "resources" / "css" / "identity.css"
KEYCLOAK_ACCOUNT = (
	ROOT / "identity" / "keycloak" / "themes" / "identity" / "account" / "resources" / "css" / "identity-account.css"
)
FRAPPE_LOGIN = PUBLIC / "identity" / "login.css"
FRAPPE_PANEL = PUBLIC / "panel" / "panel.bundle.css"
NOTICES = ROOT / "identity" / "atonota_login" / "THIRD-PARTY-NOTICES.md"
RECORD = ROOT / "PROJECT-RECORD.md"
DEBT_ROW = "`BORC(mvp)`: Giriş sayfası ve panel tasarım tokenlarını ayrı tutar"
NODE = shutil.which("node")
GIT = shutil.which("git")
PANEL_REMOTE = "https://github.com/atonota/corecore-web.git"
# The fixture commits carry the only identity this project accepts for a commit.
FIXTURE_IDENTITY = {
	"GIT_AUTHOR_NAME": "karacaismail",
	"GIT_AUTHOR_EMAIL": "35493655+karacaismail@users.noreply.github.com",
	"GIT_COMMITTER_NAME": "karacaismail",
	"GIT_COMMITTER_EMAIL": "35493655+karacaismail@users.noreply.github.com",
}


def run_fixed(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
	"""Runs a fixed argument list: an executable found on PATH and arguments written in this file."""
	return subprocess.run(
		command, cwd=cwd, capture_output=True, text=True, timeout=60, check=False, env={**os.environ, **FIXTURE_IDENTITY},
	)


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
		return run_fixed([NODE, str(SHARED / script), "--check", *extra], ROOT)

	def test_sync_check_passes(self):
		sync_run = self.run_node("sync.mjs")
		self.assertEqual(sync_run.returncode, 0, sync_run.stderr + sync_run.stdout)

	def test_sync_rejects_a_source_that_is_not_the_panel_repository(self):
		# This repository is not the panel repository. Its commit must never be recorded as the source.
		sync_run = self.run_node("sync.mjs", "--source", str(ROOT))
		self.assertNotEqual(sync_run.returncode, 0, sync_run.stdout)
		self.assertIn("atonota/corecore-web", sync_run.stderr)

	def test_sync_check_rejects_a_source_flag_without_a_value(self):
		# A missing value must not skip the source check in silence (ProPR finding on PR 177).
		for extra in (("--source",), ("--source", ""), ("--source", "--check")):
			with self.subTest(extra=extra):
				sync_run = self.run_node("sync.mjs", *extra)
				self.assertNotEqual(sync_run.returncode, 0, sync_run.stdout)
				self.assertIn("--source", sync_run.stderr)
				self.assertNotIn("uyuyor", sync_run.stdout)

	def test_every_token_section_is_generated_from_the_copy(self):
		build_run = self.run_node("build-css.mjs")
		self.assertEqual(build_run.returncode, 0, build_run.stderr + build_run.stdout)


@unittest.skipUnless(NODE and GIT, "node and git are needed")
class SourceCommitTests(unittest.TestCase):
	"""The recorded commit must be on the main branch of the panel repository (ProPR finding on PR 177)."""

	def setUp(self):
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		# The script writes next to itself. A copy of the script keeps the real copy and record untouched.
		self.backend = Path(folder.name) / "backend"
		self.backend.mkdir()
		shutil.copy(SHARED / "sync.mjs", self.backend / "sync.mjs")
		self.panel = Path(folder.name) / "panel"
		(self.panel / "design" / "shared").mkdir(parents=True)
		self.git("init", "--quiet", "--initial-branch", "main")
		self.git("remote", "add", "origin", PANEL_REMOTE)
		self.commit('{"schema": "shared-tokens/v1"}\n')
		# The remote main branch as the last fetch saw it.
		self.git("update-ref", "refs/remotes/origin/main", "HEAD")

	def git(self, *args: str) -> str:
		done = run_fixed([GIT, "-C", str(self.panel), *args], self.panel)
		self.assertEqual(done.returncode, 0, done.stderr)
		return done.stdout.strip()

	def commit(self, content: str) -> None:
		(self.panel / "design" / "shared" / "tokens.json").write_text(content, encoding="utf-8")
		self.git("add", "design/shared/tokens.json")
		self.git("commit", "--quiet", "--message", "tokens")

	def sync(self) -> subprocess.CompletedProcess[str]:
		return run_fixed([NODE, str(self.backend / "sync.mjs"), "--source", str(self.panel)], self.backend)

	def test_commit_on_the_panel_main_branch_is_recorded(self):
		sync_run = self.sync()
		self.assertEqual(sync_run.returncode, 0, sync_run.stderr + sync_run.stdout)
		record = json.loads((self.backend / "SOURCE.json").read_text(encoding="utf-8"))
		self.assertEqual(record["commit"], self.git("rev-parse", "HEAD"))

	def test_local_only_commit_is_not_recorded(self):
		self.commit('{"schema": "shared-tokens/v1", "local": true}\n')
		sync_run = self.sync()
		self.assertNotEqual(sync_run.returncode, 0, sync_run.stdout)
		self.assertIn("ana dal", sync_run.stderr)
		self.assertFalse((self.backend / "SOURCE.json").exists())
		self.assertFalse((self.backend / "tokens.json").exists())

	def test_commit_is_not_recorded_when_the_main_branch_was_never_fetched(self):
		self.git("update-ref", "-d", "refs/remotes/origin/main")
		sync_run = self.sync()
		self.assertNotEqual(sync_run.returncode, 0, sync_run.stdout)
		self.assertIn("ana dal", sync_run.stderr)
		self.assertFalse((self.backend / "SOURCE.json").exists())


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
		# The login theme renamed the stock dark mode class (AJA-5436, white label). The account console keeps it.
		dark_selectors = {KEYCLOAK_LOGIN: ":root.at-theme-dark", KEYCLOAK_ACCOUNT: ":root.pf-v5-theme-dark"}
		for path in (KEYCLOAK_LOGIN, KEYCLOAK_ACCOUNT):
			root = first_rule(token_block(path), ":root")
			with self.subTest(path=path.name):
				self.assertEqual(declared(root, "--at-color-primary"), [light["color-primary"]])
				self.assertEqual(declared(root, "--at-focus-indicator-size"), [light["focus-indicator-size"]])
				self.assertEqual(declared(root, "--at-font-ui"), [light["font-ui"]])
				self.assertEqual(declared(root, "--at-color-link"), [light["color-link"]])
				dark = first_rule(token_block(path), dark_selectors[path])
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
		# White label B4 (AJA-5417): the page asks for the font under /sign-in/. The renderer reads
		# the file from the panel font folder, so the two pages still share one font folder.
		self.assertIn("/sign-in/fonts/outfit-latin.woff2", css)
		renderer = (PUBLIC.parent / "identity" / "sign_in_files.py").read_text(encoding="utf-8")
		self.assertIn('"public/panel/fonts/outfit-latin-wght-normal.woff2"', renderer)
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
