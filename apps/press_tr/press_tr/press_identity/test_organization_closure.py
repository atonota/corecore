# SPDX-License-Identifier: AGPL-3.0
"""CC-P762 access cases run in WithdrawalTableTest with the in-memory Press account."""

from datetime import timedelta
from unittest.mock import Mock


class ReactivationAccessTests:
	def test_administrator_cannot_reactivate_as_owner(self):
		self.start(wait=3)
		self.framework.set_user = Mock()
		with self.assertRaises(self.framework.PermissionError):
			self.reactivate_account(actor="Administrator")
		self.framework.set_user.assert_not_called()

	def test_later_setting_cannot_extend_a_closed_account(self):
		self.start(wait=32)
		self.framework.db.get_single_value = lambda dt, field: 60
		self.framework.set_user = Mock()
		with self.assertRaises(self.framework.PermissionError):
			self.reactivate_account()
		self.framework.set_user.assert_not_called()

	def test_missing_deadline_blocks_reactivation_and_archiving(self):
		self.start(wait=3)
		self.record["withdraw_until"] = None
		self.framework.set_user = Mock()
		with self.assertRaises(self.framework.PermissionError):
			self.reactivate_account()
		self.framework.set_user.assert_not_called()
		self.press.clock_time += timedelta(days=60)
		self.assertEqual(self.closure.start_due_archives(), [])
		self.closure.process_site("team-a", "a.test", start=True)
		self.sites["a.test"].backup.assert_not_called()

	def test_site_ownership_and_status_are_checked_under_lock(self):
		self.start(wait=3)
		self.suspend_for_closure()
		old_time = self.sites["b.test"].suspended_at
		get_doc = self.framework.get_doc

		def changed_site(doctype, name, **kw):
			site = get_doc(doctype, name, **kw)
			self.assertTrue(kw.get("for_update"))
			if name == "a.test":
				site.team = "team-b"
			else:
				site.status = "Active"
			return site

		self.framework.get_doc = changed_site
		self.reactivate_account()
		self.sites["a.test"].unsuspend.assert_not_called()
		self.assertEqual(self.sites["b.test"].status, "Active")
		self.assertEqual(self.sites["b.test"].suspended_at, old_time)

	def test_reactivation_restores_session_and_form_after_error(self):
		self.start(wait=3)

		def change_user(user):
			self.framework.session.update(user=user, sid=user)
			self.framework.form_dict = {}

		def reject():
			self.assertEqual(self.framework.session.user, "Administrator")
			raise self.framework.PermissionError

		self.framework.set_user = change_user
		with self.assertRaises(self.framework.PermissionError):
			self.reactivate_account(save=reject)
		self.assertEqual(self.framework.session["sid"], "owner-session")
		self.assertEqual(self.framework.form_dict, {"cmd": "press.api.account.reactivate_account"})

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
