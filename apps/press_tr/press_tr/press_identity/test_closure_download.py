# SPDX-License-Identifier: AGPL-3.0
"""CC-P764 access cases run in ClosureDownloadTest with two in-memory Press companies."""

from unittest.mock import patch


class ClosureDownloadAccessTests:
	def test_get_backup_links_guest_denied(self):
		self.start("org-a")
		self.framework.session.user = "Guest"
		with patch.object(self.framework.db, "get_value") as site_lookup:
			with self.assertRaises(self.framework.PermissionError):
				self.download.get_backup_links("site-a")
			site_lookup.assert_not_called()
		self.assertEqual((self.activities, self.links), ([], []))

	def test_get_backup_links_foreign_data_denied(self):
		self.start("org-a", "org-b")
		self.sign_in("owner-b@example.test")
		self.framework.request.path = self.DOWNLOAD
		self.request_as("owner-b@example.test", "sid-new-owner-b@example.test")
		# The session may use this endpoint, but the site belongs to the other company.
		with patch.object(self.download, "backup_to_download") as backup_lookup:
			with self.assertRaises(self.framework.PermissionError):
				self.download.get_backup_links("site-a")
			backup_lookup.assert_not_called()
		self.assertEqual((self.activities, self.links), ([], []))
