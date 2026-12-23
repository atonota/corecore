"""The sign-in theme carries a neutral name (AJA-5435, white label rule).

A visitor sees the theme name in every address that the sign-in page loads. The same is true for the
names of the style and script files and for the folder of the shared files. This test reads those names
from the repository and searches them for names that must not show.

The plain names are not written here. `dev/white_label/name-digests.json` holds only SHA-256 digests of
the lowercase names. The test hashes the words and the word parts it finds and compares the digests.
"""

from __future__ import annotations

import hashlib
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIGESTS = ROOT / "dev" / "white_label" / "name-digests.json"
THEMES = ROOT / "identity" / "keycloak" / "themes"
REALMS = ROOT / "identity" / "keycloak" / "realm"
# The Keycloakify archive (AJA-4511) carries a theme too. Its name is set in the build config.
ARCHIVE_CONFIG = ROOT / "identity" / "keycloak" / "keycloakify" / "vite.config.ts"
ARCHIVE_EMAIL = ROOT / "identity" / "keycloak" / "keycloakify" / "src" / "email"
# Theme types whose files a browser or a mail reader can load.
SERVED_TYPES = ("login", "account", "email", "common")
# Realm settings that pick a theme a customer sees. The admin console is for operators only and keeps
# the stock theme of the server.
CUSTOMER_THEME_KEYS = ("loginTheme", "accountTheme", "emailTheme")
# Theme properties whose values become part of an address.
ADDRESS_PROPERTIES = ("common", "import", "styles", "stylesCommon", "scripts", "logo", "favIcon")


def digest(text: str) -> str:
	return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_digests(path: Path = DIGESTS) -> tuple[dict[int, set[str]], set[str]]:
	digest_document = json.loads(path.read_text(encoding="utf-8"))
	parts: dict[int, set[str]] = {}
	for entry in digest_document["part"]:
		parts.setdefault(int(entry["length"]), set()).add(entry["sha256"])
	return parts, set(digest_document["word"])


def banned_hits(text: str, parts: dict[int, set[str]], words: set[str]) -> list[str]:
	"""Return the places in the text that match a digest. A place is given as an offset, not as a name."""
	lowered = text.lower()
	hits = []
	for length, digests in parts.items():
		for start in range(len(lowered) - length + 1):
			if digest(lowered[start : start + length]) in digests:
				hits.append(f"part at {start}, length {length}")
	for match in re.finditer(r"[a-z0-9]+", lowered):
		if digest(match.group()) in words:
			hits.append(f"word at {match.start()}, length {len(match.group())}")
	return hits


def theme_dirs() -> list[Path]:
	return sorted(path for path in THEMES.iterdir() if path.is_dir())


def archive_theme_name() -> str:
	found = re.search(r'themeName:\s*"([^"]+)"', ARCHIVE_CONFIG.read_text(encoding="utf-8"))
	if found is None:
		raise AssertionError(f"{ARCHIVE_CONFIG.relative_to(ROOT)} sets no themeName")
	return found.group(1)


def properties(path: Path) -> dict[str, str]:
	settings = {}
	for line in path.read_text(encoding="utf-8").splitlines():
		if "=" in line and not line.lstrip().startswith("#"):
			key, setting = line.split("=", 1)
			settings[key.strip()] = setting.strip()
	return settings


class ScannerTest(unittest.TestCase):
	"""The scanner itself: it finds a name inside a longer word and a whole word."""

	def test_scanner_finds_a_part_and_a_word(self):
		parts = {6: {digest("sample")}}
		words = {digest("demo")}
		self.assertEqual(banned_hits("/resources/x/login/SampleTheme/css", parts, words), ["part at 19, length 6"])
		self.assertEqual(banned_hits("/a/demo-file.css", parts, words), ["word at 3, length 4"])
		self.assertEqual(banned_hits("/a/demonstration.css", parts, words), [])

	def test_digest_file_holds_digests_only(self):
		digest_document = json.loads(DIGESTS.read_text(encoding="utf-8"))
		digests = [entry["sha256"] for entry in digest_document["part"]] + list(digest_document["word"])
		self.assertTrue(digests)
		for sha in digests:
			self.assertRegex(sha, r"^[0-9a-f]{64}$")


class ThemeNameTest(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.parts, cls.words = load_digests()

	def assert_clean(self, text: str, where: str):
		self.assertEqual(banned_hits(text, self.parts, self.words), [], f"{where}: {text}")

	def test_theme_folder_names(self):
		self.assertTrue(theme_dirs())
		for theme in theme_dirs():
			self.assert_clean(theme.name, "theme folder")

	def test_realm_files_pick_a_neutral_theme(self):
		realm_files = sorted(REALMS.glob("*.json")) + sorted(THEMES.glob("*/test/realm/*.json"))
		names = {theme.name for theme in theme_dirs()}
		archive = archive_theme_name()
		checked = 0
		for path in realm_files:
			realm = json.loads(path.read_text(encoding="utf-8"))
			if not isinstance(realm, dict):
				continue
			for key in CUSTOMER_THEME_KEYS:
				if key not in realm:
					continue
				checked += 1
				if key == "emailTheme" and realm[key] == archive:
					# AJA-4511: the email theme ships in the archive. An email theme name reaches a reader only
					# through the address of a theme resource. The archive email theme serves no resource.
					self.assertFalse((ARCHIVE_EMAIL / "resources").exists(), "the archive email theme serves files")
					continue
				self.assert_clean(realm[key], f"{path.relative_to(ROOT)} {key}")
				self.assertIn(realm[key], names, f"{path.relative_to(ROOT)} {key} names a theme folder")
		self.assertGreaterEqual(checked, 6)

	def test_theme_properties_build_neutral_addresses(self):
		checked = 0
		for theme in theme_dirs():
			for theme_type in SERVED_TYPES:
				path = theme / theme_type / "theme.properties"
				if not path.is_file():
					continue
				values = properties(path)
				for key in ADDRESS_PROPERTIES:
					if key in values:
						checked += 1
						self.assert_clean(values[key], f"{path.relative_to(ROOT)} {key}")
		self.assertGreaterEqual(checked, 4)

	def test_served_file_names(self):
		checked = 0
		for theme in theme_dirs():
			for theme_type in SERVED_TYPES:
				resources = theme / theme_type / "resources"
				if not resources.is_dir():
					continue
				for path in sorted(resources.rglob("*")):
					if path.is_file():
						checked += 1
						self.assert_clean(str(path.relative_to(theme)), "served file")
		self.assertGreater(checked, 5)

	def test_shared_files_load_from_the_theme_itself(self):
		"""The sign-in page loads the shared files from a folder that carries the theme name.

		The server builds the address of the shared files from the "common" property. Without the
		property the address carries the name of the server product. The theme has its own "common"
		part instead. That part inherits the shared files of the server, so no file is copied.
		"""
		for theme in theme_dirs():
			login = properties(theme / "login" / "theme.properties")
			self.assertEqual(login.get("common"), f"common/{theme.name}")
			self.assertEqual(login.get("import"), f"common/{theme.name}")
			common = theme / "common" / "theme.properties"
			self.assertTrue(common.is_file(), f"{common.relative_to(ROOT)} is missing")
			self.assertIn("parent", properties(common))


if __name__ == "__main__":
	unittest.main()
