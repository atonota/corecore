# SPDX-License-Identifier: MIT
"""CC-P429: access tests of `platform_core.translation_review_api.critical_review_report`.

Frappe is a local stand-in of the "cc-p429" trial site. The drafts are sample rows.
"""

import importlib
import sys
import tempfile
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests.test_cc_p429 import (  # noqa: E402
	DELETE,
	GERMAN_DRAFT,
	SIGN_IN,
	frappe_stand_in,
	trial_app,
)

MODULE = "platform_core.translation_review_api"


class CriticalReviewReportAccess(unittest.TestCase):
	def load(self, user, roles, apps):
		stand_in = frappe_stand_in(roles)
		stand_in.session.user = user
		stand_in.get_installed_apps = lambda: list(apps)
		stand_in.get_app_path = lambda app: str(apps[app])
		previous = sys.modules.get("frappe")
		sys.modules["frappe"] = stand_in
		sys.modules.pop(MODULE, None)
		self.addCleanup(sys.modules.pop, MODULE, None)
		self.addCleanup(lambda: sys.modules.__setitem__("frappe", previous) if previous else sys.modules.pop("frappe", None))
		return importlib.import_module(MODULE), stand_in

	def test_critical_review_report_guest_denied(self):
		with tempfile.TemporaryDirectory() as folder:
			endpoint, stand_in = self.load("Guest", ["Guest"], {"cc_p429": trial_app(folder)})

			with self.assertRaises(stand_in.PermissionError):
				endpoint.critical_review_report()

	def test_critical_review_report_foreign_data_denied(self):
		with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as other:
			own = trial_app(folder)
			# The app of another site carries drafts too. This site has not installed it.
			trial_app(other)
			endpoint, stand_in = self.load("admin@example.invalid", ["Tenant Admin"], {"cc_p429": own})
			with self.assertRaises(stand_in.PermissionError):
				endpoint.critical_review_report()

			endpoint, stand_in = self.load("manager@example.invalid", ["System Manager"], {"cc_p429": own})
			reply = endpoint.critical_review_report()

			# Only the two critical rows of the installed app count.
			self.assertEqual(reply["languages"]["de"]["critical_waiting"], 2)
			# The reply carries counts only, no source text and no translation.
			text = repr(reply)
			for row in GERMAN_DRAFT:
				self.assertNotIn(row[1], text)
			self.assertNotIn(SIGN_IN, text)
			self.assertNotIn(DELETE, text)


if __name__ == "__main__":
	unittest.main()
