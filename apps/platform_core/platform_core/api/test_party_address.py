# SPDX-License-Identifier: MIT
"""Authorization of the party address entry points (PARTY-05, CC-P593).

- A guest gets 403 before any Address is read or written.
- A party that is not on this company's site gets 403. No Address changes on either site.

The in-memory party_05 sites come from `platform_core.tests.test_party_05`. Each test builds its
own sites. All parties and addresses are made up.
"""

import copy
import unittest

from platform_core.tests import test_party_05 as party05

FOREIGN_PARTY = "Cem Foods"


class TestPartyAddressAccess(unittest.TestCase):
	def setUp(self):
		self.sites = party05.TestParty05("setUp")
		self.sites.setUp()
		self.other_site = self.sites.other_site
		self.other_site.customers.add(FOREIGN_PARTY)
		self.other_site.add_address(
			"Cem Foods-Billing", FOREIGN_PARTY, address_type="Billing", is_primary_address=1
		)
		self.site = self.sites.site
		self.before = [copy.deepcopy(site.addresses) for site in (self.site, self.other_site)]

	def call(self, function, *args):
		return self.sites.call(self.site, function, *args)

	def assert_nothing_changed(self):
		self.assertEqual([self.site.addresses, self.other_site.addresses], self.before)

	def test_get_preferred_addresses_guest_denied(self):
		self.site.session_user = "Guest"
		with self.assertRaises(party05._PermissionError):
			self.call("get_preferred_addresses", party05.CUSTOMER, "Ada Traders")

	def test_get_preferred_addresses_foreign_data_denied(self):
		with self.assertRaises(party05._PermissionError):
			self.call("get_preferred_addresses", party05.CUSTOMER, FOREIGN_PARTY)

	def test_update_shipping_address_guest_denied(self):
		self.site.session_user = "Guest"
		with self.assertRaises(party05._PermissionError):
			self.call("update_shipping_address", party05.CUSTOMER, "Ada Traders", {"city": "Adana"})
		self.assert_nothing_changed()

	def test_update_shipping_address_foreign_data_denied(self):
		with self.assertRaises(party05._PermissionError):
			self.call("update_shipping_address", party05.CUSTOMER, FOREIGN_PARTY, {"city": "Adana"})
		self.assert_nothing_changed()


if __name__ == "__main__":
	unittest.main()
