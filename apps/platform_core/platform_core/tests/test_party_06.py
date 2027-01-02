# SPDX-License-Identifier: MIT
"""PARTY-06 (CC-P594): mark a party as a customer.

Expected behaviour comes from the task:

- A: giving the customer role to the same person twice creates no copy.
- B: the sales app (ERPNext) does not have to be installed. The role is then kept in `PLT Party Role`.
- Each company has its own site. A role without the Contact write right changes nothing.

The tests enter through the open SDK contract (`platform_core.sdk.mark_as_customer`) and read
the `PLT Party Role` DocType that Frappe installs. The real `platform_core.party` code runs. Only the Frappe site is an
in-memory stand-in per company; its Customer stands in for the ERPNext provider. Every person
and user is made up (`party_06`).
"""

import copy
import importlib
import json
import sys
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ROLE_DOCTYPE = "PLT Party Role"
CLERK = "party06.clerk@example.test"
VIEWER = "party06.viewer@example.test"


class _ValidationError(Exception):
	http_status_code = 417


class _PermissionError(Exception):
	http_status_code = 403


if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))
sdk = importlib.import_module("platform_core.sdk")


class FakeDocument(dict):
	def __init__(self, site, doctype, fields):
		super().__init__(fields)
		self.doctype = doctype
		self.site = site
		self.flags = types.SimpleNamespace()

	@property
	def name(self):
		return self.get("name")

	def set(self, field, field_value):
		self[field] = field_value

	def append(self, table, row):
		self.setdefault(table, []).append(dict(row))

	def insert(self):
		self.site.check(self.doctype, "create")
		self["name"] = f"{self['customer_name']}-{len(self.site.tables[self.doctype]) + 1}"
		self.site.tables[self.doctype][self["name"]] = copy.deepcopy(dict(self))
		return self

	def db_insert(self):
		self.site.tables[self.doctype][self["name"]] = copy.deepcopy(dict(self))
		return self

	def save(self):
		self.site.check(self.doctype, "write")
		self.site.saves += 1
		self.site.tables[self.doctype][self["name"]] = copy.deepcopy(dict(self))
		return self


class FakeSite:
	"""One company site. `sales_app` tells whether ERPNext and its Customer are installed."""

	RIGHTS: ClassVar[dict[str, set[tuple[str, str]]]] = {
		CLERK: {("Contact", "read"), ("Contact", "write"), ("Customer", "create")},
		VIEWER: {("Contact", "read")},
	}

	def __init__(self, company, sales_app=True):
		self.company = company
		self.conf = {}
		self.session = types.SimpleNamespace(user=CLERK)
		self.tables = {"Contact": {}, ROLE_DOCTYPE: {}, **({"Customer": {}} if sales_app else {})}
		self.saves = 0
		self.db = types.SimpleNamespace(
			exists=lambda doctype, name: (
				name in self.tables if doctype == "DocType" else name in self.tables.get(doctype, {})
			)
		)

	def check(self, doctype, right):
		if (doctype, right) not in self.RIGHTS[self.session.user]:
			raise _PermissionError(f"No {right} permission for {doctype}")

	def add_contact(self, name, first_name, last_name=""):
		self.tables["Contact"][name] = {"name": name, "first_name": first_name, "last_name": last_name}

	def has_permission(self, doctype, right, doc=None):
		if doc is not None and doc not in self.tables.get(doctype, {}):
			return False
		return (doctype, right) in self.RIGHTS[self.session.user]

	def get_doc(self, doctype, name=None):
		if isinstance(doctype, dict):
			fields = dict(doctype)
			return FakeDocument(self, fields["doctype"], fields)
		return FakeDocument(self, doctype, copy.deepcopy(self.tables[doctype][name]))

	def throw(self, message, exc=_ValidationError):
		raise exc(message)


class _FrappeProxy(types.ModuleType):
	ValidationError = _ValidationError
	PermissionError = _PermissionError
	site = None

	def __getattr__(self, attr):
		if attr == "_":
			return lambda text, context=None: text
		return getattr(type(self).site, attr)


FRAPPE = _FrappeProxy("frappe")


@contextmanager
def on_site(site):
	_FrappeProxy.site = site
	with patch.dict(sys.modules, {"frappe": FRAPPE}):
		party = importlib.import_module("platform_core.party")
		with patch.object(party, "frappe", FRAPPE), patch.object(party, "_", FRAPPE._):
			yield party


class TestParty06(unittest.TestCase):
	def setUp(self):
		self.site = FakeSite("party_06 company A")
		self.other_site = FakeSite("party_06 company B")
		for site in (self.site, self.other_site):
			site.add_contact("Ada Demir", "Ada", "Demir")

	def mark(self, site, contact):
		with on_site(site):
			return sdk.mark_as_customer(contact)

	def test_marking_the_same_person_twice_creates_no_copy(self):
		first = self.mark(self.site, "Ada Demir")
		second = self.mark(self.site, "Ada Demir")
		self.assertEqual(first, second)
		self.assertEqual((first.contact, first.provider_doctype), ("Ada Demir", "Customer"))
		customers = self.site.tables["Customer"]
		self.assertEqual(list(customers), [first.provider_name])
		self.assertEqual(customers[first.provider_name]["customer_type"], "Individual")
		self.assertEqual(customers[first.provider_name]["customer_name"], "Ada Demir")
		roles = self.site.tables[ROLE_DOCTYPE]
		self.assertEqual(
			[(row["contact"], row["role"]) for row in roles.values()], [("Ada Demir", "Customer")]
		)
		contact = self.site.tables["Contact"]["Ada Demir"]
		self.assertEqual(contact["links"], [{"link_doctype": "Customer", "link_name": first.provider_name}])
		# The second call finds the role and the link, so it does not save again.
		self.assertEqual(self.site.saves, 1)
		# A Contact already linked to a Customer by hand keeps that Customer.
		self.site.add_contact("Bora Kaya", "Bora", "Kaya")
		self.site.tables["Contact"]["Bora Kaya"]["links"] = [{"link_doctype": "Customer", "link_name": "BK"}]
		self.assertEqual(self.mark(self.site, "Bora Kaya").provider_name, "BK")
		self.assertEqual(len(customers), 1)
		self.assertEqual(len(roles), 2)
		# The other company's site is not touched.
		self.assertEqual(self.other_site.tables[ROLE_DOCTYPE], {})
		self.assertEqual(self.other_site.tables["Customer"], {})

	def test_customer_role_is_kept_without_the_sales_app(self):
		without_app = FakeSite("party_06 company C", sales_app=False)
		closed_app = FakeSite("party_06 company D")
		closed_app.conf["closed_app_modules"] = ["erpnext"]
		for site in (without_app, closed_app):
			site.add_contact("Cem Ak", "Cem", "Ak")
			first = self.mark(site, "Cem Ak")
			self.assertEqual(self.mark(site, "Cem Ak"), first)
			self.assertEqual(
				(first.contact, first.provider_doctype, first.provider_name), ("Cem Ak", None, None)
			)
			(role,) = site.tables[ROLE_DOCTYPE].values()
			self.assertEqual((role["contact"], role["role"]), ("Cem Ak", "Customer"))
			# The Contact owned by Frappe is not rewritten and gets no new field.
			self.assertEqual(
				site.tables["Contact"]["Cem Ak"], {"name": "Cem Ak", "first_name": "Cem", "last_name": "Ak"}
			)
			self.assertEqual(site.saves, 0)
		self.assertEqual(closed_app.tables["Customer"], {})

	def test_role_without_write_right_changes_nothing(self):
		for site in (self.site, self.other_site):
			before = copy.deepcopy(site.tables)
			site.session.user = VIEWER
			with self.assertRaises(_PermissionError):
				self.mark(site, "Ada Demir")
			self.assertEqual(site.tables, before)
		# A person of another company's site is not reachable from this site.
		self.site.session.user = CLERK
		with self.assertRaises(_PermissionError):
			self.mark(self.site, "Eda Sun")
		self.site.session.user = "Guest"
		with self.assertRaises(_PermissionError):
			self.mark(self.site, "Ada Demir")
		for contact in ("", None):
			self.site.session.user = CLERK
			with self.assertRaises(_ValidationError):
				self.mark(self.site, contact)

	def test_role_doctype_is_installed_with_the_sdk_module(self):
		# Frappe installs every DocType of a module in modules.txt on install and migrate.
		self.assertIn("SDK", (PACKAGE / "modules.txt").read_text().splitlines())
		folder = PACKAGE / "sdk" / "doctype" / "plt_party_role"
		meta = json.loads((folder / "plt_party_role.json").read_text())
		with on_site(self.site) as party:
			self.assertEqual(meta["name"], party.ROLE_DOCTYPE)
			self.assertEqual(
				party.role_record_name("Ada Demir", "Customer"),
				party.role_record_name("Ada Demir", "Customer"),
			)
			self.assertNotEqual(
				party.role_record_name("Ada Demir", "Customer"),
				party.role_record_name("Bora Kaya", "Customer"),
			)
		self.assertEqual((meta["module"], meta["field_order"]), ("SDK", ["contact", "role"]))
		fields = {field["fieldname"]: field for field in meta["fields"]}
		self.assertEqual((fields["contact"]["fieldtype"], fields["contact"]["options"]), ("Link", "Contact"))
		# PARTY-09 (CC-P597) adds the "Portal Invitation" row next to the customer role.
		self.assertEqual(fields["role"]["options"].splitlines(), ["Customer", "Supplier", "Portal Invitation"])
		# Only the server code writes the row; nobody creates or edits it by hand.
		self.assertEqual({(p["create"], p["write"]) for p in meta["permissions"]}, {(0, 0)})
		# The Contact owned by Frappe gets no customization from this module.
		self.assertFalse((PACKAGE / "sdk" / "custom" / "contact.json").exists())


if __name__ == "__main__":
	unittest.main()
