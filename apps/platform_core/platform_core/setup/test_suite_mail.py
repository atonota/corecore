# SPDX-License-Identifier: MIT
"""SU-14: access tests of `platform_core.setup.suite_mail.get_mail_dependencies`.

The isolated su_14 trial sites come from `platform_core.tests.test_su_14`. No mail server,
Mailroom, Suite Cloud or email is reached.
"""

import sys
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests.test_su_14 import CLOUD, JMAP_ONLY, TrialSite  # noqa: E402


class GetMailDependenciesAccess(unittest.TestCase):
	def test_get_mail_dependencies_guest_denied(self):
		with self.assertRaises(PermissionError):
			TrialSite(conf=CLOUD, mail=JMAP_ONLY).call("Guest")

	def test_get_mail_dependencies_foreign_data_denied(self):
		acme = TrialSite(conf=CLOUD, mail=JMAP_ONLY)
		globex = TrialSite()
		globex.roles = {"admin@globex.test": ["System Manager"]}
		globex.settings_readers = {"admin@globex.test"}
		# The Acme administrator has no role on the Globex site and reads nothing there.
		with self.assertRaises(PermissionError):
			globex.call("admin@acme.test")
		self.assertEqual(globex.call("admin@globex.test")["dependencies"]["suite_cloud"], "missing")
		self.assertEqual(acme.call("admin@acme.test")["dependencies"]["suite_cloud"], "ready")


if __name__ == "__main__":
	unittest.main()
