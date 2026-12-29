# SPDX-License-Identifier: AGPL-3.0
"""CW-P47: access tests of the service announcement list.

``tests/test_service_announcements.py`` runs these tests without a site.
"""


class ServiceAnnouncementAccessTests:
	def test_list_service_announcements_guest_denied(self):
		self.sign_out()
		with self.assertRaises(PermissionError):
			self.list_shown()

	def test_list_service_announcements_foreign_data_denied(self):
		# The band has no team data. A request that names a team is refused, not answered.
		self.form["team"] = "team-beta"
		with self.assertRaises(PermissionError):
			self.list_shown()
