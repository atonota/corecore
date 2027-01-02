# SPDX-License-Identifier: MIT
"""PARTY-03 (CC-P591): a person's dated links to organizations.

- A: links to two organizations with different roles, and a link whose end date has passed, are
  tracked apart.
- B: an overlapping copy of the same link (same organization and role) is never stored twice.

The links are the Dynamic Link rows of a Frappe Contact. Saves run the Contact `validate` hooks
that `hooks.py` registers, as Frappe runs them. Each test builds two party_03 company sites in
memory. All people and organizations are made up.
"""

import importlib
import sys
import types
import unittest
from copy import deepcopy
from datetime import date
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
CLERK, VIEWER = "party03.clerk@example.test", "party03.viewer@example.test"
ALPHA, BETA = ("Customer", "party03 Alpha Ltd"), ("Supplier", "party03 Beta AS")


class _ValidationError(Exception):
	pass


class _PermissionError(Exception):
	pass


def _load():
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text, context=None: text
	frappe.ValidationError, frappe.PermissionError = _ValidationError, _PermissionError

	def throw(message, exc=_ValidationError):
		raise exc(message)

	frappe.throw = throw
	with patch.dict(sys.modules, {"frappe": frappe}):
		modules = [
			importlib.import_module(f"platform_core.{name}") for name in ("party", "party_affiliation")
		]
	return importlib.import_module("platform_core.hooks"), modules


hooks, (party, party_affiliation) = _load()
MODULES = {module.__name__: module for module in (party, party_affiliation)}


class Row(dict):
	def set(self, field, field_value):
		self[field] = field_value


class Contact(dict):
	doctype = "Contact"

	def __init__(self, site, fields):
		super().__init__(deepcopy(fields))
		self.site = site
		self["links"] = [Row(row) for row in self.get("links", [])]

	def set(self, field, field_value):
		self[field] = field_value

	def append(self, table, row):
		self[table].append(Row(row))

	def save(self):
		"""`Document.save`: the write right, then the registered `validate` hooks, then the row."""
		if not self.site.has_permission("Contact", "write", doc=self["name"]):
			raise _PermissionError("No permission for Contact")
		for path in hooks.doc_events["Contact"]["validate"]:
			module, function = path.rsplit(".", 1)
			getattr(MODULES[module], function)(self, "validate")
		self.site.contacts[self["name"]] = {**self, "links": [dict(row) for row in self["links"]]}


class Site:
	"""One company site: its Contacts, organizations and the rights of each user."""

	def __init__(self):
		self.contacts = {"Elif Demir": {"name": "Elif Demir", "first_name": "Elif", "links": []}}
		self.organizations = {ALPHA, BETA}
		self.rights = {CLERK: {"read", "write"}, VIEWER: {"read"}}
		self.user = CLERK

	def has_permission(self, doctype, right="read", doc=None):
		exists = doc in self.contacts if doctype == "Contact" else (doctype, doc) in self.organizations
		return exists and right in self.rights[self.user]

	def get_doc(self, doctype, name):
		return Contact(self, self.contacts[name])


class TestParty03(unittest.TestCase):
	def setUp(self):
		self.site, self.other_site = Site(), Site()
		self.use(self.site)

	def use(self, site):
		for name in ("has_permission", "get_doc"):
			self.enterContext(patch.object(party_affiliation.frappe, name, getattr(site, name), create=True))

	def record(self, organization, role, valid_from, valid_to=None):
		return party_affiliation.record_affiliation("Elif Demir", *organization, role, valid_from, valid_to)

	def test_two_organizations_roles_and_an_ended_link_are_tracked_apart(self):
		self.record(ALPHA, "Buyer", "2025-01-01", "2025-12-31")
		self.record(BETA, "Advisor", "2026-03-01")
		links = party_affiliation.person_affiliations("Elif Demir")
		self.assertEqual(
			[(link.link_name, link.role) for link in links], [(ALPHA[1], "Buyer"), (BETA[1], "Advisor")]
		)
		on_date = date(2026, 6, 1)
		self.assertEqual([link.active_on(on_date) for link in links], [False, True])
		# A new role at the same organization is a new link. The ended link keeps its dates.
		links = self.record(ALPHA, "Director", date(2026, 2, 1))
		self.assertEqual(len(links), 3)
		self.assertEqual((links[0].valid_from, links[0].valid_to), (date(2025, 1, 1), date(2025, 12, 31)))
		self.assertEqual([link.role for link in links if link.active_on(on_date)], ["Advisor", "Director"])
		with self.assertRaises(_ValidationError):
			self.record(BETA, "Auditor", "2026-05-01", "2026-04-30")
		self.assertEqual(len(self.site.contacts["Elif Demir"]["links"]), 3)
		self.assertEqual(self.other_site.contacts["Elif Demir"]["links"], [])

	def test_an_overlapping_copy_of_the_same_link_is_not_stored_twice(self):
		self.record(ALPHA, "Buyer", "2025-01-01", "2025-06-30")
		links = self.record(ALPHA, " buyer ", "2025-05-01", "2025-12-31")
		self.assertEqual(
			[(link.valid_from, link.valid_to) for link in links], [(date(2025, 1, 1), date(2025, 12, 31))]
		)
		self.assertEqual(len(self.record(ALPHA, "Buyer", "2025-03-01", "2025-04-01")), 1)
		# A later period that does not overlap is a separate link.
		self.assertEqual(len(self.record(ALPHA, "Buyer", "2027-01-01")), 2)
		# A Desk save with two overlapping rows goes through the same Contact hook.
		contact = self.site.get_doc("Contact", "Elif Demir")
		contact.append("links", {"link_doctype": BETA[0], "link_name": BETA[1], "custom_plt_role": "Advisor"})
		contact.append("links", {"link_doctype": BETA[0], "link_name": BETA[1], "custom_plt_role": "Advisor"})
		contact.save()
		self.assertEqual(len(self.site.contacts["Elif Demir"]["links"]), 3)

	def test_role_without_write_right_and_other_company_save_nothing(self):
		self.site.user = VIEWER
		with self.assertRaises(_PermissionError):
			self.record(ALPHA, "Buyer", "2025-01-01")
		self.assertEqual(party_affiliation.person_affiliations("Elif Demir"), [])
		# Company B does not know company A's organization.
		self.other_site.organizations = set()
		self.use(self.other_site)
		with self.assertRaises(_PermissionError):
			self.record(ALPHA, "Buyer", "2025-01-01")
		self.assertEqual(self.other_site.contacts["Elif Demir"]["links"], [])
		self.assertEqual(self.site.contacts["Elif Demir"]["links"], [])

	def test_hooks_and_described_fields_are_registered(self):
		self.assertIn(
			"platform_core.party_affiliation.merge_contact_links", hooks.doc_events["Contact"]["validate"]
		)
		self.assertIn("platform_core.party_affiliation.ensure", hooks.after_install)
		self.assertIn("platform_core.party_affiliation.ensure", hooks.after_migrate)
		for field in party_affiliation.FIELDS:
			self.assertTrue(field["description"])


if __name__ == "__main__":
	unittest.main()
