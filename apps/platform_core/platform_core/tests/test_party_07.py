# SPDX-License-Identifier: MIT
"""PARTY-07 (CC-P595): mark a party as a supplier.

Expected behaviour comes from the task:

- A: one organization becomes a supplier once. A second call adds no copy.
- B: without the accounting app (ERPNext) the role is a light `PLT Party Role` row. It can be
  removed and added again.
- Each company has its own site. A role without the write right changes nothing.

The tests enter through the open SDK contract (`platform_core.sdk.mark_organization_as_supplier`). The real
`platform_core.party` code runs. Only the Frappe site is an in-memory stand-in per company; its
Supplier stands in for the ERPNext provider. Every organization and user is made up (`party_07`).
"""

import copy
import importlib
import json
import sys
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ROLE_DOCTYPE = "PLT Party Role"
REFERENCE_DOCTYPE = "PLT Party Organization"
BUYER = "party07.buyer@example.test"
VIEWER = "party07.viewer@example.test"
ORG_ID = "org_" + "a" * 32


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

	def insert(self):
		self.site.check(self.doctype, "create")
		self["name"] = f"SUP-{len(self.site.tables[self.doctype]) + 1}"
		self.site.tables[self.doctype][self["name"]] = dict(self)
		return self

	def db_insert(self):
		self.site.tables[self.doctype].setdefault(self.get("name") or f"row-{id(self)}", dict(self))
		return self


class FakeSite:
	"""One company site. Without `accounting` the organization lives in CRM Organization alone."""

	RIGHTS = {
		BUYER: {("CRM Organization", "write"), ("Supplier", "create")},
		VIEWER: {("CRM Organization", "read")},
	}

	def __init__(self, accounting=True):
		self.conf = {}
		self.session = types.SimpleNamespace(user=BUYER)
		self.tables = {"CRM Organization": {}, REFERENCE_DOCTYPE: {}, ROLE_DOCTYPE: {}}
		if accounting:
			self.tables["Supplier"] = {}
		self.db = types.SimpleNamespace(
			exists=lambda doctype, name: (
				name in self.tables if doctype == "DocType" else name in self.tables.get(doctype, {})
			),
			delete=lambda doctype, name: self.tables[doctype].pop(name, None),
		)

	def check(self, doctype, right):
		if (doctype, right) not in self.RIGHTS.get(self.session.user, set()):
			raise _PermissionError(f"No {right} permission for {doctype}")

	def add_organization(self, name, organization_id):
		self.tables["CRM Organization"][name] = {"name": name, "organization_name": name}
		self.tables[REFERENCE_DOCTYPE][f"por-{name}"] = {
			"name": f"por-{name}",
			"organization_id": organization_id,
			"provider_doctype": "CRM Organization",
			"provider_name": name,
		}

	def has_permission(self, doctype, right, doc=None):
		if doc is not None and doc not in self.tables.get(doctype, {}):
			return False
		return (doctype, right) in self.RIGHTS.get(self.session.user, set())

	def get_all(self, doctype, filters=None, fields=None, order_by=None, limit=None):
		rows = [row for row in self.tables[doctype].values() if filters.items() <= row.items()]
		return [{field: row[field] for field in fields} for row in rows][:limit]

	def get_doc(self, doctype, name=None):
		if isinstance(doctype, dict):
			return FakeDocument(self, doctype["doctype"], dict(doctype))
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


def roles(site):
	return [(row["organization_id"], row["role"]) for row in site.tables[ROLE_DOCTYPE].values()]


class TestParty07(unittest.TestCase):
	def setUp(self):
		self.site = FakeSite()
		self.other_site = FakeSite()
		for site in (self.site, self.other_site):
			site.add_organization("Deniz Lojistik", ORG_ID)

	def call(self, site, action, organization_id=ORG_ID):
		with on_site(site):
			return getattr(sdk, action)(organization_id)

	def test_one_organization_becomes_a_supplier_once(self):
		first = self.call(self.site, "mark_organization_as_supplier")
		second = self.call(self.site, "mark_organization_as_supplier")
		self.assertEqual(first, second)
		self.assertEqual((first.organization_id, first.provider_doctype), (ORG_ID, "Supplier"))
		suppliers = self.site.tables["Supplier"]
		self.assertEqual(list(suppliers), [first.provider_name])
		supplier = suppliers[first.provider_name]
		self.assertEqual((supplier["supplier_name"], supplier["supplier_type"]), ("Deniz Lojistik", "Company"))
		# The Supplier shares the organization ID; the organization is not copied as a second party.
		references = self.site.tables[REFERENCE_DOCTYPE].values()
		self.assertEqual(
			sorted((row["provider_doctype"], row["organization_id"]) for row in references),
			[("CRM Organization", ORG_ID), ("Supplier", ORG_ID)],
		)
		self.assertEqual(roles(self.site), [(ORG_ID, "Supplier")])
		# The other company's site is not touched.
		self.assertEqual((roles(self.other_site), self.other_site.tables["Supplier"]), ([], {}))

	def test_role_is_removed_and_added_again_without_accounting(self):
		for site in (FakeSite(accounting=False), FakeSite()):
			if "Supplier" in site.tables:
				site.conf["closed_app_modules"] = ["erpnext"]
			site.add_organization("Kuzey Tekstil", ORG_ID)
			first = self.call(site, "mark_organization_as_supplier")
			self.assertEqual((first.organization_id, first.provider_doctype, first.provider_name), (ORG_ID, None, None))
			self.assertEqual(roles(site), [(ORG_ID, "Supplier")])
			self.assertIsNone(self.call(site, "remove_supplier_role"))
			self.assertEqual(roles(site), [])
			self.assertIsNone(self.call(site, "remove_supplier_role"))
			self.assertEqual(self.call(site, "mark_organization_as_supplier"), first)
			self.assertEqual(roles(site), [(ORG_ID, "Supplier")])
			self.assertEqual(site.tables.get("Supplier", {}), {})

	def test_role_without_write_right_changes_nothing(self):
		self.call(self.site, "mark_organization_as_supplier")
		for site in (self.site, self.other_site):
			before = copy.deepcopy(site.tables)
			for user in (VIEWER, "Guest"):
				site.session.user = user
				for action in ("mark_organization_as_supplier", "remove_supplier_role"):
					with self.assertRaises(_PermissionError):
						self.call(site, action)
			self.assertEqual(site.tables, before)
		# An organization of another company's site is not reachable from this site.
		self.site.session.user = BUYER
		with self.assertRaises(LookupError):
			self.call(self.site, "mark_organization_as_supplier", "org_" + "b" * 32)
		for bad in ("", None, "org_1"):
			with self.assertRaises(_ValidationError):
				self.call(self.site, "mark_organization_as_supplier", bad)

	def test_removing_an_organization_role_preserves_a_contact_named_like_its_id(self):
		with on_site(self.site) as party:
			contact_key = party.role_record_name(ORG_ID, "Supplier")
		roles = self.site.tables[ROLE_DOCTYPE]
		contact = {"name": contact_key, "contact": ORG_ID, "role": "Supplier"}
		roles[contact_key] = contact
		self.call(self.site, "mark_organization_as_supplier")
		self.assertEqual(len(roles), 2)
		self.call(self.site, "remove_supplier_role")
		self.assertEqual(roles, {contact_key: contact})

	def test_role_row_keeps_person_and_organization_roles_apart(self):
		meta = json.loads((PACKAGE / "sdk" / "doctype" / "plt_party_role" / "plt_party_role.json").read_text())
		fields = {field["fieldname"]: field for field in meta["fields"]}
		self.assertEqual(fields["role"]["options"].split("\n"), ["Customer", "Supplier"])
		self.assertEqual((fields["organization_id"]["fieldtype"], fields["organization_id"]["read_only"]), ("Data", 1))
		self.assertTrue(all(field.get("description") for field in meta["fields"]))
		with on_site(self.site) as party:
			self.assertNotEqual(
				party.role_record_name(ORG_ID, "Supplier"), party.role_record_name(ORG_ID, "Customer")
			)


if __name__ == "__main__":
	unittest.main()
