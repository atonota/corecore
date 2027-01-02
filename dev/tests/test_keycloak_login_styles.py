# SPDX-License-Identifier: MIT
"""The sign-in theme loads its style sheets in a fixed order, and each sheet stays under the line limit."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOGIN = ROOT / "identity" / "keycloak" / "themes" / "identity" / "login"
CSS = LOGIN / "resources" / "css"
LIMIT = 999


def styles() -> list[str]:
	"""Returns the style sheets that theme.properties loads, in load order."""
	for line in (LOGIN / "theme.properties").read_text(encoding="utf-8").splitlines():
		if line.startswith("styles="):
			return line.removeprefix("styles=").split()
	raise AssertionError("theme.properties has no styles line")


class LoginStyleSheetsTest(unittest.TestCase):
	def test_every_loaded_sheet_exists_and_stays_under_the_limit(self):
		# css/base.css is the stock style that login-style/build.sh generates at build time. It is not tracked.
		for name in (sheet for sheet in styles() if sheet != "css/base.css"):
			with self.subTest(sheet=name):
				path = LOGIN / "resources" / name
				self.assertTrue(path.is_file(), name)
				self.assertLessEqual(len(path.read_text(encoding="utf-8").splitlines()), LIMIT)

	def test_focus_and_motion_rules_load_after_the_tokens_and_rules(self):
		order = styles()
		self.assertEqual(order[:3], ["css/base.css", "css/identity.css", "css/identity-interaction.css"])
		main = (CSS / "identity.css").read_text(encoding="utf-8")
		interaction = (CSS / "identity-interaction.css").read_text(encoding="utf-8")
		# The token block stays where design/shared/build-css.mjs writes it.
		self.assertIn("/* tokens:start */", main)
		self.assertNotIn("tokens:start", interaction)
		for marker in ("box-shadow: var(--at-focus-bar);", "outline: 2px solid CanvasText;", ":root:not([data-at-motion]) *"):
			with self.subTest(marker=marker):
				self.assertIn(marker, interaction)
				self.assertNotIn(marker, main)


if __name__ == "__main__":
	unittest.main()
