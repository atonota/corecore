# SPDX-License-Identifier: MIT
"""Authorization of the party contact channel entry point (PARTY-04, CC-P592).

- A guest gets 403 before any Contact is read or written.
- A Contact that is only on another company's site gets 403. No Contact changes on either site.

The in-memory party_04 sites come from `platform_core.tests.test_party_04`. Each test builds its
own sites. All people are made up.
"""

import copy
import unittest

from platform_core.tests import test_party_04 as party04

FOREIGN_CONTACT = "Cem Aydin"


class TestPartyChannelsAccess(unittest.TestCase):
	def setUp(self):
		self.sites = party04.TestParty04("setUp")
		self.sites.setUp()
		self.site = self.sites.site
		self.other_site = self.sites.other_site
		self.other_site.contacts[FOREIGN_CONTACT] = {
			"name": FOREIGN_CONTACT,
			"email_id": "cem@example.test",
			"email_ids": [{"email_id": "cem@example.test", "is_primary": 1}],
			"phone_nos": [],
		}
		self.before = [copy.deepcopy(site.contacts) for site in (self.site, self.other_site)]

	def assert_nothing_changed(self):
		self.assertEqual([self.site.contacts, self.other_site.contacts], self.before)

	def test_add_contact_channel_guest_denied(self):
		self.site.session_user = "Guest"
		with self.assertRaises(party04._PermissionError):
			self.sites.call(self.site, party04.CONTACT, "email", "deniz.new@example.test", primary=1)
		self.assert_nothing_changed()

	def test_add_contact_channel_foreign_data_denied(self):
		with self.assertRaises(party04._PermissionError):
			self.sites.call(self.site, FOREIGN_CONTACT, "email", "cem.new@example.test", primary=1)
		self.assert_nothing_changed()


if __name__ == "__main__":
	unittest.main()
