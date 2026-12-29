# SPDX-License-Identifier: AGPL-3.0
"""Permission cases shared by the isolated Press feedback tests."""

import importlib
import secrets


class FeedbackAccessTests:
	def test_receive_guest_denied(self):
		self.report(signed=False)
		self.assertEqual(self.site.response["http_status_code"], 401)
		self.assertFalse(self.rows)

	def test_receive_foreign_data_denied(self):
		self.site.conf["outbound_email_feedback_secret"] = secrets.token_hex(32)
		self.report()
		self.assertEqual(self.site.response["http_status_code"], 401)
		self.assertFalse(self.rows)

	def test_unblock_guest_denied(self):
		self.site.only_for.side_effect = PermissionError
		api = importlib.import_module("press_tr.outbound_email.feedback")
		with self.assertRaises(PermissionError):
			api.unblock("reader@example.test")
		self.site.only_for.assert_called_once_with("System Manager")
		self.site.db.exists.assert_not_called()

	def test_unblock_foreign_data_denied(self):
		self.report()
		self.block.check_permission.side_effect = PermissionError
		api = importlib.import_module("press_tr.outbound_email.feedback")
		with self.assertRaises(PermissionError):
			api.unblock("reader@example.test")
		self.block.check_permission.assert_called_once_with("delete")
		self.block.delete.assert_not_called()
		self.assertTrue(self.rows)
