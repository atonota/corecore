# SPDX-License-Identifier: MIT
"""Refusal tests of the pending approvals endpoint (CC-P410).

The security gate asks for a guest test and a foreign data test for each endpoint.
Frappe is the local stand-in of the "cc-p410" trial site.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests.test_cc_p410 import LEAVE, LEAVE_ROLE, ApprovalCase, _PermissionError


class PendingApprovalsRefusalTests(ApprovalCase):
	STRANGER = "cc-p410.yabanci@example.test"

	def setUp(self):
		super().setUp()
		self.site.add_user(self.STRANGER)
		self.site.request(LEAVE, "SLR-0001", self.LEAVE_REQUESTER, "Waiting Manager", 4, [LEAVE_ROLE])

	def test_list_pending_approvals_guest_denied(self):
		with self.assertRaises(_PermissionError):
			self.pending("Guest")
		# A website user without the Desk User role cannot read Workflow Action rows in Frappe.
		self.site.roles[self.APPROVER].discard("Desk User")
		with self.assertRaises(_PermissionError):
			self.pending(self.APPROVER)

	def test_list_pending_approvals_foreign_data_denied(self):
		# The approval belongs to the approver's role. A member without the role sees nothing.
		self.assertEqual(self.pending(self.STRANGER)["approvals"], [])
		# The requester sees no approval of their own record.
		self.assertEqual(self.pending(self.LEAVE_REQUESTER)["approvals"], [])
		self.assertEqual(len(self.pending(self.APPROVER)["approvals"]), 1)


if __name__ == "__main__":
	unittest.main()
