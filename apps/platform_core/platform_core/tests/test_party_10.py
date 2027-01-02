# SPDX-License-Identifier: MIT
"""PARTY-10 (CC-P598): look for possible duplicate people in permitted records.

Expected behaviour comes from the task:

- A: near matches are listed with their reasons.
- B: similar names are never merged on their own.
- Each company has its own site. A role without the Contact read right sees nothing.

The tests enter through the open SDK contract (`platform_core.sdk.find_possible_duplicates`).
The real `platform_core.party` code and the existing `sdk.name_match` keys run. Only the Frappe
site is an in-memory stand-in per company. Every person and user is made up (`party_10`).
"""

import copy
import importlib
import sys
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
CLERK = "party10.clerk@example.test"
LIMITED = "party10.limited@example.test"
OUTSIDER = "party10.outsider@example.test"


class _ValidationError(Exception):
	http_status_code = 417


class _PermissionError(Exception):
	http_status_code = 403


if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))
sdk = importlib.import_module("platform_core.sdk")


class FakeSite:
	"""One company site. `hidden` stands in for Frappe user permissions on Contact rows."""

	def __init__(self, company):
		self.company = company
		self.conf = {}
		self.session = types.SimpleNamespace(user=CLERK)
		self.contacts = {}
		self.hidden = {CLERK: set(), LIMITED: set()}
		self.writes = []
		self.db = types.SimpleNamespace(
			exists=lambda doctype, name: name in self.contacts,
			set_value=lambda *args, **kwargs: self.writes.append(("set_value", args)),
			delete=lambda *args, **kwargs: self.writes.append(("delete", args)),
		)

	def add_contact(self, name, first_name, last_name="", email_id="", mobile_no=""):
		self.contacts[name] = {
			"name": name,
			"first_name": first_name,
			"last_name": last_name,
			"email_id": email_id,
			"mobile_no": mobile_no,
		}

	def _visible(self, name):
		user = self.session.user
		return user in self.hidden and name in self.contacts and name not in self.hidden[user]

	def has_permission(self, doctype, right, doc=None):
		if doctype != "Contact" or right != "read" or self.session.user not in self.hidden:
			return False
		return doc is None or self._visible(doc)

	def get_doc(self, doctype, name=None):
		return copy.deepcopy(self.contacts[name])

	def get_list(self, doctype, fields=None, filters=None, limit_page_length=20, order_by=None):
		if not self.has_permission(doctype, "read"):
			raise _PermissionError("No read permission for Contact")
		rows = [copy.deepcopy(row) for name, row in sorted(self.contacts.items()) if self._visible(name)]
		return [{field: row.get(field) for field in fields} for row in rows][:limit_page_length]

	def rename_doc(self, *args, **kwargs):
		self.writes.append(("rename_doc", args))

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


class TestParty10(unittest.TestCase):
	def setUp(self):
		self.site = FakeSite("party_10 company A")
		self.other_site = FakeSite("party_10 company B")
		self.site.add_contact("Ada Demir", "Ada", "Demir", "ada@party10.test", "+90 555 000 11 22")
		self.site.add_contact("ADA DEMİR-2", "ADA", "DEMİR")
		self.site.add_contact("Ada Demir Cyrillic", "Ада", "Демир")
		self.site.add_contact("Adda Demirr", "Adda", "Demirr")
		self.site.add_contact("Zeynep Ak", "Zeynep", "Ak", " ADA@party10.test ")
		self.site.add_contact("Cem Sun", "Cem", "Sun", mobile_no="0090-555-000-1122")
		self.site.add_contact("Bora Kaya", "Bora", "Kaya", "bora@party10.test", "+90 555 999 88 77")
		self.other_site.add_contact("Ada Demir", "Ada", "Demir", "ada@party10.test")
		self.other_site.add_contact("Ada Demir-B", "Ada", "Demir")

	def find(self, site, contact):
		with on_site(site):
			return sdk.find_possible_duplicates(contact)

	def test_near_matches_are_listed_with_reasons(self):
		found = {candidate.contact: candidate.reasons for candidate in self.find(self.site, "Ada Demir")}
		self.assertEqual(
			found,
			{
				"ADA DEMİR-2": ("same_name", "similar_sound"),
				"Ada Demir Cyrillic": ("same_name", "similar_sound"),
				"Adda Demirr": ("similar_sound",),
				"Zeynep Ak": ("same_email",),
				"Cem Sun": ("same_phone",),
			},
		)
		# The strongest match comes first; the person itself and unrelated people are not listed.
		self.assertEqual(self.find(self.site, "Ada Demir")[0].reasons, ("same_name", "similar_sound"))
		# A tenant spelling variant from the site dictionary counts as the same name.
		self.site.conf["name_variation_dictionary"] = {"BORA": ["BORAN"]}
		self.site.add_contact("Boran Kaya", "Boran", "Kaya")
		(variant,) = self.find(self.site, "Bora Kaya")
		self.assertEqual((variant.contact, variant.reasons[0]), ("Boran Kaya", "same_name"))
		# Only permitted records are searched: a hidden row of the same name is not reported.
		self.site.session.user = LIMITED
		self.site.hidden[LIMITED] = {"ADA DEMİR-2", "Zeynep Ak"}
		found = {candidate.contact for candidate in self.find(self.site, "Ada Demir")}
		self.assertEqual(found, {"Ada Demir Cyrillic", "Adda Demirr", "Cem Sun"})
		# The other company's site sees only its own people.
		found = {candidate.contact for candidate in self.find(self.other_site, "Ada Demir")}
		self.assertEqual(found, {"Ada Demir-B"})

	def test_similar_names_are_never_merged(self):
		before = copy.deepcopy(self.site.contacts)
		candidates = self.find(self.site, "Ada Demir")
		self.assertTrue(candidates)
		self.assertEqual(self.site.contacts, before)
		self.assertEqual(self.site.writes, [])
		self.assertEqual(self.other_site.writes, [])
		# The result is read only and carries no merge action.
		with self.assertRaises(AttributeError):
			candidates[0].reasons = ()

	def test_search_needs_the_contact_read_right(self):
		for site in (self.site, self.other_site):
			site.session.user = OUTSIDER
			with self.assertRaises(_PermissionError):
				self.find(site, "Ada Demir")
		# A person hidden from this user, or of another company's site, is not reachable.
		self.site.session.user = LIMITED
		self.site.hidden[LIMITED] = {"Ada Demir"}
		with self.assertRaises(_PermissionError):
			self.find(self.site, "Ada Demir")
		self.site.session.user = CLERK
		with self.assertRaises(_PermissionError):
			self.find(self.site, "Ada Demir-B")
		self.site.session.user = "Guest"
		with self.assertRaises(_PermissionError):
			self.find(self.site, "Ada Demir")
		self.site.session.user = CLERK
		for contact in ("", None):
			with self.assertRaises(_ValidationError):
				self.find(self.site, contact)
		self.assertEqual(self.site.writes, [])


if __name__ == "__main__":
	unittest.main()
