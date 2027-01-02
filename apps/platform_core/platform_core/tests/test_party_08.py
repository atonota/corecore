# SPDX-License-Identifier: MIT
"""PARTY-08 (CC-P596): keep the simultaneous roles of a party apart.

Expected behaviour comes from the task:

- A: removing the customer role keeps the supplier role and the common record (the Contact).
- B: the supplier role stands on its own `PLT Party Role` row and `Supplier` Dynamic Link, so the
  two roles of one person never share or replace a row.
- Each company has its own site. A user without the Contact write right changes nothing.

The tests enter through the open SDK contract and reuse the in-memory site of PARTY-06. The
real `platform_core.party` code runs. Every person and user is made up (`party_08`).
"""

import copy
import unittest

from platform_core.tests.test_party_06 import (
	CLERK,
	ROLE_DOCTYPE,
	VIEWER,
	FakeDocument,
	FakeSite,
	_PermissionError,
	_ValidationError,
	on_site,
	sdk,
)


class SupplierDocument(FakeDocument):
	def insert(self):
		if self.doctype != "Supplier":
			return super().insert()
		self.site.check(self.doctype, "create")
		self["name"] = f"{self['supplier_name']}-S{len(self.site.tables[self.doctype]) + 1}"
		self.site.tables[self.doctype][self["name"]] = copy.deepcopy(dict(self))
		return self


class Party08Site(FakeSite):
	RIGHTS = {
		CLERK: FakeSite.RIGHTS[CLERK] | {("Supplier", "create")},
		VIEWER: FakeSite.RIGHTS[VIEWER],
	}

	def __init__(self, company, sales_app=True):
		super().__init__(company, sales_app)
		if sales_app:
			self.tables["Supplier"] = {}
		self.db.delete = lambda doctype, filters: self.tables[doctype].pop(filters["name"], None)

	def get_doc(self, doctype, name=None):
		doc = super().get_doc(doctype, name)
		return SupplierDocument(self, doc.doctype, dict(doc))


def call(site, function, contact):
	with on_site(site):
		return getattr(sdk, function)(contact)


def roles(site):
	return sorted((row["contact"], row["role"]) for row in site.tables[ROLE_DOCTYPE].values())


class TestParty08(unittest.TestCase):
	def setUp(self):
		self.site = Party08Site("party_08 company A")
		self.other_site = Party08Site("party_08 company B")
		for site in (self.site, self.other_site):
			site.add_contact("Ada Demir", "Ada", "Demir")
			call(site, "mark_as_customer", "Ada Demir")
			call(site, "mark_as_supplier", "Ada Demir")

	def test_removing_the_customer_role_keeps_the_supplier_and_the_contact(self):
		supplier = call(self.site, "mark_as_supplier", "Ada Demir")
		self.assertEqual((supplier.contact, supplier.provider_doctype), ("Ada Demir", "Supplier"))
		customer_name = next(iter(self.site.tables["Customer"]))
		call(self.site, "remove_customer_role", "Ada Demir")
		self.assertEqual(roles(self.site), [("Ada Demir", "Supplier")])
		contact = self.site.tables["Contact"]["Ada Demir"]
		self.assertEqual(contact["links"], [{"link_doctype": "Supplier", "link_name": supplier.provider_name}])
		self.assertEqual(list(self.site.tables["Supplier"]), [supplier.provider_name])
		# The Customer keeps its history; only the person's customer role ends.
		self.assertIn(customer_name, self.site.tables["Customer"])
		self.assertEqual(call(self.site, "mark_as_supplier", "Ada Demir"), supplier)
		# A second removal finds nothing to remove and changes nothing.
		before = copy.deepcopy(self.site.tables)
		call(self.site, "remove_customer_role", "Ada Demir")
		self.assertEqual(self.site.tables, before)
		# The other company's site keeps both roles.
		self.assertEqual(roles(self.other_site), [("Ada Demir", "Customer"), ("Ada Demir", "Supplier")])

	def test_each_role_has_its_own_row_and_link(self):
		self.assertEqual(roles(self.site), [("Ada Demir", "Customer"), ("Ada Demir", "Supplier")])
		links = [link["link_doctype"] for link in self.site.tables["Contact"]["Ada Demir"]["links"]]
		self.assertEqual(links, ["Customer", "Supplier"])
		(supplier,) = self.site.tables["Supplier"].values()
		self.assertEqual((supplier["supplier_name"], supplier["supplier_type"]), ("Ada Demir", "Individual"))
		# Without the sales app both roles are still kept apart in their own rows.
		without_app = Party08Site("party_08 company C", sales_app=False)
		without_app.add_contact("Cem Ak", "Cem", "Ak")
		for function in ("mark_as_customer", "mark_as_supplier", "remove_customer_role"):
			call(without_app, function, "Cem Ak")
		self.assertEqual(roles(without_app), [("Cem Ak", "Supplier")])
		self.assertEqual(without_app.saves, 0)

	def test_role_removal_without_write_right_changes_nothing(self):
		for site in (self.site, self.other_site):
			before = copy.deepcopy(site.tables)
			site.session.user = VIEWER
			with self.assertRaises(_PermissionError):
				call(site, "remove_customer_role", "Ada Demir")
			with self.assertRaises(_PermissionError):
				call(site, "mark_as_supplier", "Ada Demir")
			self.assertEqual(site.tables, before)
		self.site.session.user = CLERK
		with self.assertRaises(_PermissionError):
			call(self.site, "remove_customer_role", "Eda Sun")
		with self.assertRaises(_ValidationError):
			call(self.site, "remove_customer_role", "")
		self.site.session.user = "Guest"
		with self.assertRaises(_PermissionError):
			call(self.site, "remove_customer_role", "Ada Demir")


if __name__ == "__main__":
	unittest.main()
