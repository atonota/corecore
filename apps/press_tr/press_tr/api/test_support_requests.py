# SPDX-License-Identifier: AGPL-3.0
"""CW-P40: access tests of the customer's own support request list.

``tests/test_support_requests.py`` runs these tests without a site.
"""


class SupportRequestAccessTests:
	def test_list_open_requests_guest_denied(self):
		self.add_request("sup-1", team="team-alpha")
		self.sign_out()
		with self.assertRaises(PermissionError):
			self.list_requests()

	def test_list_open_requests_foreign_data_denied(self):
		self.add_request("sup-foreign", team="team-beta")
		self.assertEqual(self.list_requests(), {"requests": [], "has_next_page": False})
