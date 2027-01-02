# SPDX-License-Identifier: MIT
"""Authorization tests of the endpoint `platform_core.approval_transition.apply_approval`.

The trial site is the "cc-p409" stand-in of `platform_core.tests.test_cc_p409`.
"""

import unittest

from platform_core.tests.test_cc_p409 import TrialSite, _PermissionError

SEEN_VERSION = "2026-12-28 12:00:01"


class TestApplyApprovalAccess(unittest.TestCase):
	def assert_refused_and_unchanged(self, site):
		with self.assertRaises(_PermissionError):
			site.approve(SEEN_VERSION)
		self.assertEqual((site.record["workflow_state"], site.version, site.audit), ("Draft", 1, []))

	def test_apply_approval_guest_denied(self):
		self.assert_refused_and_unchanged(TrialSite("Guest", ["Purchase Manager"]))

	def test_apply_approval_foreign_data_denied(self):
		# The user has the approver role, but the record belongs to a company the user cannot write.
		self.assert_refused_and_unchanged(
			TrialSite("manager@other-company.test", ["Purchase Manager"], writable=False)
		)


if __name__ == "__main__":
	unittest.main()
