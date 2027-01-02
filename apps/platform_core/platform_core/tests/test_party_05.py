# SPDX-License-Identifier: MIT
"""PARTY-05 (CC-P593): billing and shipping addresses of a party stay apart.

Expected behaviour comes from the task:

- A: when the shipping address is updated, the earlier billing address does not change.
- B: the billing and shipping marks are read from the Frappe Address and its Dynamic Link rows.
- Each company has its own site. A role without the write right changes nothing.

The tests call the HTTP entry points of `platform_core.api.party_address`, where the product is
called. The real `platform_core.party_address` code runs. Only the Frappe site is an in-memory
stand-in. Its Address save follows Frappe 16.68.0: `validate_preferred_address` clears the same
mark on the party's other Address (frappe/contacts/doctype/address/address.py:92-101 and 368-369),
and the save checks the Address permission. Each test builds its own party_05 sites, so the
examples share no data. All parties and addresses are made up.
"""

import copy
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
CLERK = "party05.clerk@example.test"
VIEWER = "party05.viewer@example.test"
CUSTOMER = "Customer"
MARKS = ("is_primary_address", "is_shipping_address")


class _ValidationError(Exception):
	http_status_code = 417


class _PermissionError(Exception):
	http_status_code = 403


def _module(name: str, **attrs) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attrs)
	return module


def _load():
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	try:
		importlib.import_module("frappe")
		return (
			importlib.import_module("platform_core.party_address"),
			importlib.import_module("platform_core.api.party_address"),
		)
	except ImportError:
		pass
	frappe = _module("frappe", _=lambda text, context=None: text, whitelist=lambda **kw: lambda fn: fn)
	# The package `__init__` of `platform_core.api` needs a bench. Only this one entry point is loaded.
	api = _module("platform_core.api", __path__=[str(PACKAGE / "api")])
	with patch.dict(sys.modules, {"frappe": frappe, "platform_core.api": api}):
		return (
			importlib.import_module("platform_core.party_address"),
			importlib.import_module("platform_core.api.party_address"),
		)


party_address, endpoint = _load()


class FakeAddress(dict):
	"""An Address document: fields are keys, `links` holds the Dynamic Link rows."""

	def __init__(self, site, fields):
		super().__init__(fields)
		self.site = site

	@property
	def name(self):
		return self.get("name")

	def save(self):
		self.site.check("Address", "write")
		self.site.store(self)

	def insert(self):
		self.site.check("Address", "create")
		title = self.get("address_title") or self["links"][0]["link_name"]
		self["name"] = f"{title}-{self['address_type']}-{len(self.site.addresses) + 1}"
		self.site.store(self)


class FakeSite:
	"""One company site with its Customers, Addresses and role rights."""

	RIGHTS = {
		CLERK: {(CUSTOMER, "read"), (CUSTOMER, "write"), ("Address", "write"), ("Address", "create")},
		VIEWER: {(CUSTOMER, "read")},
	}

	def __init__(self, company):
		self.company = company
		self.customers = set()
		# Customer.customer_primary_address: the billing address that ERPNext prints on invoices.
		self.primary_address = {}
		self.addresses = {}
		# Activity Log and PLT Activity Event rows that the audit history appends (PARTY-14).
		self.rows = []
		self.session_user = CLERK

	def check(self, doctype, right):
		if (doctype, right) not in self.RIGHTS[self.session_user]:
			raise _PermissionError(f"No {right} permission for {doctype}")

	def store(self, doc):
		# address.py:92-101: a set mark is cleared on the linked party's other Address.
		for mark in MARKS:
			if doc.get(mark):
				for link in doc["links"]:
					for other in self._linked(link["link_doctype"], link["link_name"]):
						if other["name"] != doc["name"] and other.get(mark):
							other[mark] = 0
		row = copy.deepcopy(dict(doc))
		row.setdefault("disabled", 0)
		self.addresses[doc["name"]] = row

	def _linked(self, link_doctype, link_name):
		return [
			row
			for row in self.addresses.values()
			if {"link_doctype": link_doctype, "link_name": link_name} in row["links"]
		]

	def add_address(self, name, customer, **fields):
		self.addresses[name] = {
			"name": name,
			"disabled": 0,
			"is_primary_address": 0,
			"is_shipping_address": 0,
			"links": [{"link_doctype": CUSTOMER, "link_name": customer}],
			**fields,
		}

	def frappe(self):
		"""The `frappe` functions the product code calls, bound to this site."""
		site = self

		def get_list(doctype, filters, pluck, order_by, limit):
			if doctype != "Address" or pluck != "name":
				raise AssertionError(doctype)
			wanted = {condition[-3]: condition[-1] for condition in filters}
			rows = [
				row
				for row in site._linked(wanted.pop("link_doctype"), wanted.pop("link_name"))
				if all((row.get(field) or 0) == expected for field, expected in wanted.items())
			]
			return [row["name"] for row in rows][:limit]

		def get_doc(doctype=None, name=None, **audit_row):
			if audit_row:
				row = {"doctype": doctype, "name": name, **audit_row}
				return types.SimpleNamespace(db_insert=lambda: site.rows.append(copy.deepcopy(row)))
			if isinstance(doctype, dict):
				fields = dict(doctype)
				fields.pop("doctype")
				return FakeAddress(site, fields)
			return FakeAddress(site, copy.deepcopy(site.addresses[name]))

		def has_permission(doctype, right, doc=None):
			if doctype == CUSTOMER and doc not in site.customers:
				return False
			return (doctype, right) in site.RIGHTS[site.session_user]

		def throw(message, exc=_ValidationError):
			raise exc(message)

		def get_value(doctype, name, field):
			if (doctype, field) != (CUSTOMER, "customer_primary_address") or name not in site.customers:
				raise AssertionError((doctype, name, field))
			return site.primary_address.get(name)

		return types.SimpleNamespace(
			_=lambda text, context=None: text,
			db=types.SimpleNamespace(
				get_value=get_value,
				exists=lambda doctype, name: any(row["name"] == name for row in site.rows),
			),
			session=types.SimpleNamespace(user=site.session_user),
			get_list=get_list,
			get_doc=get_doc,
			has_permission=has_permission,
			throw=throw,
			ValidationError=_ValidationError,
			PermissionError=_PermissionError,
		)


class TestParty05(unittest.TestCase):
	def setUp(self):
		self.site = FakeSite("party_05 company A")
		self.other_site = FakeSite("party_05 company B")
		for site in (self.site, self.other_site):
			site.customers.add("Ada Traders")
			site.add_address(
				"Ada Traders-Billing",
				"Ada Traders",
				address_type="Billing",
				address_line1="1 Invoice Street",
				city="Izmir",
				country="Turkey",
				is_primary_address=1,
				is_shipping_address=1,
			)

	def call(self, site, function, *args):
		fake = site.frappe()
		with (
			patch.object(party_address, "frappe", fake),
			patch.object(party_address, "_", fake._),
			patch.object(endpoint, "frappe", fake),
			patch.object(endpoint, "_", fake._),
		):
			return getattr(endpoint, function)(*args)

	def test_updating_the_shipping_address_keeps_the_billing_address(self):
		billing_before = copy.deepcopy(self.site.addresses["Ada Traders-Billing"])
		shipping_change = self.call(
			self.site,
			"update_shipping_address",
			CUSTOMER,
			"Ada Traders",
			'{"address_line1": "9 Dock Road", "city": "Mersin", "country": "Turkey"}',
		)
		shipping = self.site.addresses[shipping_change["shipping"]]
		self.assertEqual(shipping_change["billing"], "Ada Traders-Billing")
		self.assertNotEqual(shipping_change["shipping"], "Ada Traders-Billing")
		self.assertEqual((shipping["address_line1"], shipping["city"]), ("9 Dock Road", "Mersin"))
		self.assertEqual((shipping["is_shipping_address"], shipping["is_primary_address"]), (1, 0))
		self.assertEqual(shipping["address_type"], "Shipping")
		# The billing record keeps every field and its billing mark. Frappe only moved the shipping mark.
		billing = self.site.addresses["Ada Traders-Billing"]
		self.assertEqual(billing, {**billing_before, "is_shipping_address": 0})
		# A second update changes the shipping record in place. The billing record stays as it was.
		again = self.call(
			self.site, "update_shipping_address", CUSTOMER, "Ada Traders", {"address_line1": "11 Dock Road"}
		)
		self.assertEqual(again["shipping"], shipping_change["shipping"])
		self.assertEqual(self.site.addresses[shipping_change["shipping"]]["address_line1"], "11 Dock Road")
		self.assertEqual(self.site.addresses["Ada Traders-Billing"], billing)
		self.assertEqual(len(self.site.addresses), 2)
		# The other company's site keeps its own shared address.
		self.assertEqual(len(self.other_site.addresses), 1)
		self.assertEqual(self.other_site.addresses["Ada Traders-Billing"]["is_shipping_address"], 1)

	def test_billing_and_shipping_marks_are_read_from_address(self):
		self.assertEqual(
			self.call(self.site, "get_preferred_addresses", CUSTOMER, "Ada Traders"),
			{"billing": "Ada Traders-Billing", "shipping": "Ada Traders-Billing"},
		)
		self.site.addresses["Ada Traders-Billing"]["is_shipping_address"] = 0
		self.site.add_address(
			"Ada Traders-Shipping", "Ada Traders", address_type="Shipping", is_shipping_address=1
		)
		self.site.add_address("Old Store-Shipping", "Ada Traders", address_type="Shipping", disabled=1)
		self.assertEqual(
			self.call(self.site, "get_preferred_addresses", CUSTOMER, "Ada Traders"),
			{"billing": "Ada Traders-Billing", "shipping": "Ada Traders-Shipping"},
		)
		# A shipping address shared with another party is not edited. The party gets its own record.
		self.site.addresses["Ada Traders-Shipping"]["links"].append(
			{"link_doctype": CUSTOMER, "link_name": "Bora Imports"}
		)
		shipping_change = self.call(
			self.site,
			"update_shipping_address",
			CUSTOMER,
			"Ada Traders",
			{"address_line1": "3 Pier Lane", "city": "Bursa", "country": "Turkey"},
		)
		self.assertNotIn(shipping_change["shipping"], ("Ada Traders-Shipping", "Ada Traders-Billing"))
		self.assertNotIn("address_line1", self.site.addresses["Ada Traders-Shipping"])
		self.assertEqual(self.site.addresses["Ada Traders-Billing"]["address_line1"], "1 Invoice Street")

	def assert_billing_record_is_not_edited(self, name):
		billing_before = copy.deepcopy(self.site.addresses[name])
		new = {"address_line1": "5 Quay Street", "city": "Samsun", "country": "Turkey"}
		shipping_change = self.call(self.site, "update_shipping_address", CUSTOMER, "Ada Traders", new)
		self.assertNotEqual(shipping_change["shipping"], name)
		shipping = self.site.addresses[shipping_change["shipping"]]
		self.assertEqual((shipping["address_type"], shipping["city"]), ("Shipping", "Samsun"))
		self.assertEqual(self.site.addresses[name], {**billing_before, "is_shipping_address": 0})

	def test_address_of_type_billing_is_not_edited_as_shipping(self):
		# A Billing address without the billing mark is still the invoice address.
		self.site.addresses["Ada Traders-Billing"].update(is_primary_address=0, is_shipping_address=1)
		self.assert_billing_record_is_not_edited("Ada Traders-Billing")

	def test_customer_primary_address_is_not_edited_as_shipping(self):
		self.site.addresses["Ada Traders-Billing"]["is_shipping_address"] = 0
		self.site.add_address(
			"Ada Traders-Shipping", "Ada Traders", address_type="Shipping", is_shipping_address=1
		)
		self.site.primary_address["Ada Traders"] = "Ada Traders-Shipping"
		self.assert_billing_record_is_not_edited("Ada Traders-Shipping")

	def test_new_shipping_address_needs_line_city_and_country(self):
		before = copy.deepcopy(self.site.addresses)
		for values in ({"address_line1": "3 Pier Lane"}, {"address_line1": "3 Pier Lane", "city": "Bursa"}):
			with self.assertRaises(_ValidationError) as raised:
				self.call(self.site, "update_shipping_address", CUSTOMER, "Ada Traders", values)
			self.assertIn("country", str(raised.exception))
		self.assertEqual(self.site.addresses, before)

	def test_role_without_write_right_changes_nothing(self):
		for site in (self.site, self.other_site):
			before = copy.deepcopy(site.addresses)
			site.session_user = VIEWER
			with self.assertRaises(_PermissionError):
				self.call(site, "update_shipping_address", CUSTOMER, "Ada Traders", {"city": "Adana"})
			self.assertEqual(site.addresses, before)
		# A party of another company's site is not reachable from this site.
		self.site.session_user = CLERK
		with self.assertRaises(_PermissionError):
			self.call(self.site, "update_shipping_address", CUSTOMER, "Cem Foods", {"city": "Adana"})
		with self.assertRaises(_PermissionError):
			self.call(self.site, "get_preferred_addresses", CUSTOMER, "Cem Foods")

	def test_marks_and_links_cannot_be_sent(self):
		before = copy.deepcopy(self.site.addresses)
		for values in ({"is_primary_address": 0}, {"links": []}, {}, "not json"):
			with self.assertRaises(_ValidationError):
				self.call(self.site, "update_shipping_address", CUSTOMER, "Ada Traders", values)
		self.assertEqual(self.site.addresses, before)


if __name__ == "__main__":
	unittest.main()
