# SPDX-License-Identifier: MIT
"""PARTY-14 (CC-P602): a party's address change shows in the shared activity feed.

Expected behaviour comes from the task:

- A: after one address change, the party's activity feed shows the change exactly once.
- B: no Address field value can be read back from the history.
- Each company has its own site. A role without the party read right cannot read the feed.

The tests call the product entry points `platform_core.api.party_address.update_shipping_address`
and `platform_core.activity_feed.list_events`. The real party address, audit history and feed
code runs. Only the Frappe site is the in-memory party_05 stand-in, extended with the Activity Log
and PLT Activity Event tables. Each test builds its own party_14 sites. All data is made up.
"""

import json
import sys
import types
import unittest
from unittest.mock import patch

from platform_core.tests import test_party_05 as party05

PARTY = "Ada Traders"
# Values a caller sends for the shipping address. None of them may show in the history.
SHIPPING = {
	"address_line1": "9 Dock Road",
	"city": "Mersin",
	"country": "Turkey",
	"phone": "+90 555 014 1414",
	"email_id": "dock.party14@example.test",
}


def _feed_module():
	stub = types.ModuleType("frappe")
	stub.whitelist = lambda **options: lambda fn: fn
	with patch.dict(sys.modules, {"frappe": stub}):
		from platform_core import activity_feed

	return activity_feed


activity_feed = _feed_module()


class FeedSite(party05.FakeSite):
	"""A party_05 site whose stored audit rows are also read through the activity feed."""

	def frappe(self):
		fake = super().frappe()
		site = self
		address_doc = fake.get_doc

		def get_doc(doctype=None, name=None, **audit_row):
			if doctype == party05.CUSTOMER:
				return types.SimpleNamespace(check_permission=lambda right: site.check_party(name, right))
			return address_doc(doctype, name, **audit_row)

		def get_all(doctype, *, filters, fields, start, page_length, order_by):
			rows = [
				row
				for row in site.rows
				if row["doctype"] == doctype and all(row[key] == wanted for key, wanted in filters.items())
			]
			return [{field: row[field] for field in fields} for row in rows][start:][:page_length]

		fake.get_doc = get_doc
		fake.get_all = get_all
		fake.local = types.SimpleNamespace(site=self.company, session=fake.session)
		return fake

	def check_party(self, name, right):
		if name not in self.customers:
			raise party05._PermissionError(f"{name} is not on this site")
		self.check(party05.CUSTOMER, right)


class TestParty14(unittest.TestCase):
	def setUp(self):
		self.sites = party05.TestParty05("setUp")
		self.sites.site = self.site = FeedSite("party_14 company A")
		self.sites.other_site = self.other_site = FeedSite("party_14 company B")
		for site in (self.site, self.other_site):
			site.customers.add(PARTY)
			site.add_address(
				"Ada Traders-Billing",
				PARTY,
				address_type="Billing",
				address_line1="1 Invoice Street",
				city="Izmir",
				country="Turkey",
				is_primary_address=1,
				is_shipping_address=1,
			)

	def change_address(self, site, values):
		return self.sites.call(site, "update_shipping_address", party05.CUSTOMER, PARTY, values)

	def feed(self, site):
		fake = site.frappe()
		with patch.object(activity_feed, "frappe", fake):
			return activity_feed.list_events(party05.CUSTOMER, PARTY)

	def test_address_change_shows_once_in_the_activity_feed(self):
		# The first change inserts a Shipping Address and moves the shipping mark off the billing one.
		self.change_address(self.site, SHIPPING)
		events = self.feed(self.site)
		self.assertEqual(
			[(event["event_code"], event["message"]) for event in events],
			[("party.address_changed", f"The address of {PARTY} was changed.")],
		)
		# A second change edits that record in place and adds one more event, not two.
		self.change_address(self.site, {"city": "Adana"})
		self.assertEqual(len(self.feed(self.site)), 2)
		# The other company's site has no event for its own party of the same name.
		self.assertEqual(self.feed(self.other_site), [])

	def test_hidden_address_values_cannot_be_read_from_history(self):
		self.change_address(self.site, SHIPPING)
		# Neither the feed nor any stored audit row carries an Address field value.
		stored = json.dumps([self.feed(self.site), self.site.rows], default=str)
		for address_text in (*SHIPPING.values(), "1 Invoice Street", "Izmir"):
			with self.subTest(address_text=address_text):
				self.assertNotIn(address_text, stored)
		event = next(row for row in self.site.rows if row["doctype"] == "PLT Activity Event")
		self.assertEqual(json.loads(event["parameters"]), [PARTY])
		# A role without the party read right and a party of another site get no history at all.
		self.site.session_user = "party14.outsider@example.test"
		self.site.RIGHTS = {**self.site.RIGHTS, self.site.session_user: set()}
		with self.assertRaises(party05._PermissionError):
			self.feed(self.site)
		self.site.customers.discard(PARTY)
		self.site.session_user = party05.CLERK
		with self.assertRaises(party05._PermissionError):
			self.feed(self.site)


if __name__ == "__main__":
	unittest.main()
