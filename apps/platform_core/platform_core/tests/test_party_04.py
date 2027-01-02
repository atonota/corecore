# SPDX-License-Identifier: MIT
"""PARTY-04 (CC-P592): a party keeps several contact channels on its Frappe Contact.

Expected behaviour comes from the task:

- A: when the primary email changes, the second email and the phone rows stay.
- B: an invalid channel is refused and the Contact does not change.
- Each company has its own site. A role without the Contact write right changes nothing.

The tests call the HTTP entry point `platform_core.api.party_channels.add_contact_channel`. The real
`platform_core.party_channels` and SDK code runs. Only the Frappe site is an in-memory stand-in.
Its Contact save follows Frappe 16: `set_primary_email` refuses two primary rows and copies the
primary row to `email_id`, and `set_primary("phone")` does the same for the phone
(frappe/contacts/doctype/contact/contact.py). Each test builds its own party_04 sites. All people
are made up.
"""

import copy
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
CLERK = "party04.clerk@example.test"
VIEWER = "party04.viewer@example.test"
RIGHTS = {(CLERK, "read"), (CLERK, "write"), (VIEWER, "read")}
CONTACT = "Deniz Kaya"


class _ValidationError(Exception):
	http_status_code = 417


class _PermissionError(Exception):
	http_status_code = 403


def _load():
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	try:
		importlib.import_module("frappe")
		return (
			importlib.import_module("platform_core.party_channels"),
			importlib.import_module("platform_core.api.party_channels"),
		)
	except ImportError:
		pass
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text, context=None: text
	frappe.whitelist = lambda **kw: lambda fn: fn
	# The package `__init__` of `platform_core.api` needs a bench. Only this one entry point is loaded.
	api = types.ModuleType("platform_core.api")
	api.__path__ = [str(PACKAGE / "api")]
	with patch.dict(sys.modules, {"frappe": frappe, "platform_core.api": api}):
		return (
			importlib.import_module("platform_core.party_channels"),
			importlib.import_module("platform_core.api.party_channels"),
		)


party_channels, endpoint = _load()


class FakeRow(dict):
	def set(self, field, field_value):
		self[field] = field_value


class FakeContact(dict):
	def __init__(self, site, fields):
		super().__init__(copy.deepcopy(fields))
		self.site = site
		for table in ("email_ids", "phone_nos"):
			self[table] = [FakeRow(row) for row in self.get(table, [])]

	@property
	def name(self):
		return self["name"]

	def append(self, table, row):
		self[table].append(FakeRow(row))
		return self[table][-1]

	def save(self):
		if (self.site.session_user, "write") not in RIGHTS:
			raise _PermissionError("No write permission for Contact")
		# contact.py set_primary_email and set_primary("phone"/"mobile_no").
		for table, field, mark, target in party_channels.CHANNELS.values():
			marked = [row[field] for row in self[table] if row.get(mark)]
			if len(marked) > 1:
				raise _ValidationError(f"Only one {mark} can be set as primary.")
			self[target] = marked[0] if marked else ""
		self.site.contacts[self.name] = copy.deepcopy({**self, "site": None})


class FakeSite:
	def __init__(self, company):
		self.company = company
		self.session_user = CLERK
		self.contacts = {
			CONTACT: {
				"name": CONTACT,
				"email_id": "deniz@example.test",
				"phone": "+90 555 000 0001",
				"mobile_no": "",
				"email_ids": [
					{"email_id": "deniz@example.test", "is_primary": 1},
					{"email_id": "deniz.work@example.test", "is_primary": 0},
				],
				"phone_nos": [
					{"phone": "+90 555 000 0001", "is_primary_phone": 1, "is_primary_mobile_no": 0}
				],
			}
		}

	def frappe(self):
		site = self

		def has_permission(doctype, right, doc=None):
			return doctype == "Contact" and doc in site.contacts and (site.session_user, right) in RIGHTS

		def throw(message, exc=_ValidationError):
			raise exc(message)

		return types.SimpleNamespace(
			_=lambda text, context=None: text,
			session=types.SimpleNamespace(user=site.session_user),
			get_doc=lambda doctype, name: FakeContact(site, site.contacts[name]),
			has_permission=has_permission,
			throw=throw,
			ValidationError=_ValidationError,
			PermissionError=_PermissionError,
		)


class TestParty04(unittest.TestCase):
	def setUp(self):
		self.site = FakeSite("party_04 company A")
		self.other_site = FakeSite("party_04 company B")

	def call(self, site, *args, **kwargs):
		fake = site.frappe()
		with (
			patch.object(party_channels, "frappe", fake),
			patch.object(party_channels, "_", fake._),
			patch.object(endpoint, "frappe", fake),
			patch.object(endpoint, "_", fake._),
		):
			return endpoint.add_contact_channel(*args, **kwargs)

	def emails(self, site=None):
		rows = (site or self.site).contacts[CONTACT]["email_ids"]
		return {row["email_id"]: row["is_primary"] for row in rows}

	def test_primary_email_change_keeps_the_other_channels(self):
		primaries = self.call(self.site, CONTACT, "email", " deniz.new@example.test ", primary=1)
		contact = self.site.contacts[CONTACT]
		self.assertEqual(contact["email_id"], "deniz.new@example.test")
		self.assertEqual(
			self.emails(),
			{"deniz@example.test": 0, "deniz.work@example.test": 0, "deniz.new@example.test": 1},
		)
		self.assertEqual(contact["phone"], "+90 555 000 0001")
		self.assertEqual(len(contact["phone_nos"]), 1)
		self.assertEqual(primaries["email_id"], "deniz.new@example.test")
		# An existing row becomes primary again. No second row with the same address is added.
		self.call(self.site, CONTACT, "email", "DENIZ.WORK@example.test", "1")
		self.assertEqual(self.site.contacts[CONTACT]["email_id"], "deniz.work@example.test")
		self.assertEqual(len(self.emails()), 3)
		# A mobile number is added beside the phone. The primary phone stays.
		self.call(self.site, CONTACT, "mobile", "+90 532 000 0002", primary=True)
		contact = self.site.contacts[CONTACT]
		self.assertEqual((contact["phone"], contact["mobile_no"]), ("+90 555 000 0001", "+90 532 000 0002"))
		self.assertEqual(len(contact["phone_nos"]), 2)
		# The other company's site keeps its own Contact.
		self.assertEqual(self.other_site.contacts[CONTACT]["email_id"], "deniz@example.test")
		self.assertEqual(len(self.emails(self.other_site)), 2)

	def test_invalid_channel_is_refused(self):
		before = copy.deepcopy(self.site.contacts)
		for kind, channel_value in (
			("email", "deniz.example.test"),
			("email", "deniz@localhost"),
			("email", ""),
			("phone", "call me"),
			("phone", "12"),
			("mobile", "+90 532 000 0002​"),
			("fax", "+90 555 000 0003"),
			("email", None),
		):
			with self.assertRaises(_ValidationError, msg=(kind, channel_value)):
				self.call(self.site, CONTACT, kind, channel_value, primary=1)
		self.assertEqual(self.site.contacts, before)

	def test_role_without_write_right_changes_nothing(self):
		for site in (self.site, self.other_site):
			before = copy.deepcopy(site.contacts)
			site.session_user = VIEWER
			with self.assertRaises(_PermissionError):
				self.call(site, CONTACT, "email", "deniz.new@example.test", primary=1)
			self.assertEqual(site.contacts, before)
		# A Contact of another company's site is not reachable from this site.
		self.site.session_user = CLERK
		with self.assertRaises(_PermissionError):
			self.call(self.site, "Cem Aydin", "email", "cem@example.test")
		self.site.session_user = "Guest"
		with self.assertRaises(_PermissionError):
			self.call(self.site, CONTACT, "email", "deniz.new@example.test")


if __name__ == "__main__":
	unittest.main()
