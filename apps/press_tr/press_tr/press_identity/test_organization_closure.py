# SPDX-License-Identifier: AGPL-3.0
"""CC-P762 access cases run in WithdrawalTableTest with the in-memory Press account."""


class ReactivationAccessTests:
	def test_reactivate_account_guest_denied(self):
		self.start(wait=3)
		self.suspend_for_closure()
		with self.assertRaises(self.framework.PermissionError):
			self.reactivate_account(actor="Guest")
		self.framework.db.get_values.assert_not_called()
		self.assertEqual(self.press.teams["team-a"]["enabled"], 0)
		self.assertIsNotNone(self.record["delete_on"])

	def test_reactivate_account_foreign_data_denied(self):
		self.start(wait=3)
		self.suspend_for_closure()
		# The row now belongs to somebody else. Check its owner again under the lock.
		with self.assertRaises(self.framework.PermissionError):
			self.reactivate_account(user="other-owner@example.test")
		self.framework.db.get_values.assert_called_once()
		self.assertEqual(self.press.teams["team-a"]["enabled"], 0)
		self.assertIsNotNone(self.record["delete_on"])
		for site in self.sites.values():
			site.unsuspend.assert_not_called()
