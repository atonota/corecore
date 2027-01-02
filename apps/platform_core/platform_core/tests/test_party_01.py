# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001 (one test sends a Cyrillic letter on purpose)
"""PARTY-01 (CC-P589): a person is saved as a Frappe Contact without a login account.

Expected behaviour comes from the task:

- A: a single name and a name of several parts are stored. The SDK person name rules hold.
- B: two different people with the same name stay two Contacts. They are never merged.
- Each company has its own site. A role without the Contact create right saves nothing.

The tests save the Contact where the product saves it: the document events that `hooks.py`
registers for Contact run around the save, as Frappe runs them. The real `platform_core.party`,
`platform_core.record_identity` and SDK code runs. Only the Frappe site is an in-memory stand-in.
Its naming and its full name follow the Frappe 16 Contact controller
(frappe/contacts/doctype/contact/contact.py, `autoname` lines 54-63 and `get_full_name` line 543).
Each test builds its own party_01 sites, so the examples share no data. All people are made up.
"""

import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
FIELD = "custom_plt_surrogate_id"
CLERK = "party01.clerk@example.test"
GUEST_ROLE_USER = "party01.member@example.test"
CREATE_ROLE = "Sales User"


class _ValidationError(Exception):
	http_status_code = 417


class _PermissionError(Exception):
	http_status_code = 403


def _frappe_stand_in() -> types.ModuleType:
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text, context=None: text
	frappe.ValidationError = _ValidationError
	frappe.PermissionError = _PermissionError

	def throw(message, exc=_ValidationError):
		raise exc(message)

	frappe.throw = throw
	return frappe


def _load():
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	hooks = importlib.import_module("platform_core.hooks")
	try:
		importlib.import_module("frappe")
		return (
			hooks,
			importlib.import_module("platform_core.party"),
			importlib.import_module("platform_core.record_identity"),
			importlib.import_module("platform_core.party_affiliation"),
		)
	except ImportError:
		pass
	stand_ins = {
		"frappe": _frappe_stand_in(),
		"frappe.custom": types.ModuleType("frappe.custom"),
		"frappe.custom.doctype": types.ModuleType("frappe.custom.doctype"),
		"frappe.custom.doctype.custom_field": types.ModuleType("frappe.custom.doctype.custom_field"),
		"frappe.custom.doctype.custom_field.custom_field": types.ModuleType(
			"frappe.custom.doctype.custom_field.custom_field"
		),
	}
	stand_ins["frappe.custom.doctype.custom_field.custom_field"].create_custom_field = None
	with patch.dict(sys.modules, stand_ins):
		party = importlib.import_module("platform_core.party")
		record_identity = importlib.import_module("platform_core.record_identity")
		party_affiliation = importlib.import_module("platform_core.party_affiliation")
	return hooks, party, record_identity, party_affiliation


hooks, party, record_identity, party_affiliation = _load()
# The hook paths of hooks.py resolve to the modules loaded above.
MODULES = {module.__name__: module for module in (party, record_identity, party_affiliation)}


class FakeMeta:
	def has_field(self, field: str) -> bool:
		return field == FIELD


class FakeContact(dict):
	"""A Contact document: fields are keys, as in a Frappe document."""

	doctype = "Contact"
	meta = FakeMeta()

	def __getattr__(self, field):
		return self.get(field)

	def __init__(self, fields: dict):
		super().__init__(fields)
		self.is_new = lambda: not self.get("name")

	def set(self, field, field_value):
		self[field] = field_value


class FakeSite:
	"""One company site. Contacts are rows; roles carry the Contact create right."""

	def __init__(self, company: str):
		self.company = company
		self.contacts: dict[str, dict] = {}
		self.users: set[str] = set()
		self.roles = {CLERK: {CREATE_ROLE}, GUEST_ROLE_USER: {"Website User"}}
		self.session_user = CLERK

	def _run_hooks(self, doc, event: str) -> None:
		for path in hooks.doc_events.get("Contact", {}).get(event, []):
			module, function = path.rsplit(".", 1)
			getattr(MODULES[module], function)(doc, event)

	def _full_name(self, doc) -> str:
		# frappe/contacts/doctype/contact/contact.py:543 get_full_name
		return " ".join(
			part.strip() for part in (doc.first_name, doc.middle_name, doc.last_name) if part and part.strip()
		)

	def insert(self, **fields) -> FakeContact:
		"""`frappe.get_doc({"doctype": "Contact", ...}).insert()` without `ignore_permissions`."""
		if CREATE_ROLE not in self.roles[self.session_user]:
			raise _PermissionError("No permission for Contact")
		doc = FakeContact(fields)
		self._run_hooks(doc, "before_insert")
		# contact.py:54-63 autoname: the full name, a number when the name exists.
		base = self._full_name(doc)
		name, number = base, 0
		while name in self.contacts:
			number += 1
			name = f"{base}-{number}"
		self._run_hooks(doc, "before_validate")
		doc.full_name = self._full_name(doc)
		doc["full_name"] = doc.full_name
		self._run_hooks(doc, "validate")
		doc["name"] = name
		self.contacts[name] = dict(doc)
		return doc


class TestParty01(unittest.TestCase):
	def setUp(self):
		self.site = FakeSite("party_01 company A")
		self.other_site = FakeSite("party_01 company B")

	def test_single_and_multi_part_names_are_stored_with_sdk_rules(self):
		single = self.site.insert(first_name="Sukarno")
		several = self.site.insert(first_name="Gabriel", last_name="García Márquez")
		self.assertEqual(self.site.contacts["Sukarno"]["first_name"], "Sukarno")
		self.assertFalse(self.site.contacts["Sukarno"].get("last_name"))
		self.assertEqual(self.site.contacts["Gabriel García Márquez"]["last_name"], "García Márquez")
		# The SDK type reads the stored Contact. The language order comes from the SDK.
		self.assertEqual(party.person_name(single).display_name("en"), "Sukarno")
		self.assertEqual(party.person_name(several).display_name("es"), "Gabriel García Márquez")
		japanese = self.site.insert(first_name="Taro", last_name="Yamada", salutation="Dr")
		self.assertEqual(party.person_name(japanese).display_name("ja"), "Dr Yamada Taro")
		# No login account: the Contact has no user and the site has no new User.
		for row in self.site.contacts.values():
			self.assertFalse(row.get("user"))
		self.assertEqual(self.site.users, set())
		# SDK rule (CC-P256): a word that mixes Latin and Cyrillic letters is refused before the save.
		with self.assertRaises(_ValidationError):
			self.site.insert(first_name="pаypal")
		with self.assertRaises(_ValidationError):
			self.site.insert(first_name="Ali", last_name="Ve‍li")
		self.assertEqual(len(self.site.contacts), 3)

	def test_two_people_with_the_same_name_are_not_merged(self):
		first = self.site.insert(first_name="Ayşe", last_name="Yılmaz", email_id="ayse.a@example.test")
		second = self.site.insert(first_name="Ayşe", last_name="Yılmaz", email_id="ayse.b@example.test")
		self.assertEqual(sorted(self.site.contacts), ["Ayşe Yılmaz", "Ayşe Yılmaz-1"])
		self.assertNotEqual(first[FIELD], second[FIELD])
		self.assertEqual(self.site.contacts["Ayşe Yılmaz"]["email_id"], "ayse.a@example.test")
		self.assertEqual(self.site.contacts["Ayşe Yılmaz-1"]["email_id"], "ayse.b@example.test")
		self.assertEqual(party.person_name(first), party.person_name(second))
		# The other company's site keeps its own people.
		self.assertEqual(self.other_site.contacts, {})
		self.other_site.insert(first_name="Ayşe", last_name="Yılmaz")
		self.assertEqual(list(self.other_site.contacts), ["Ayşe Yılmaz"])
		self.assertEqual(len(self.site.contacts), 2)

	def test_role_without_create_right_saves_nothing(self):
		self.site.session_user = GUEST_ROLE_USER
		with self.assertRaises(_PermissionError):
			self.site.insert(first_name="Deniz")
		self.assertEqual(self.site.contacts, {})

	def test_hook_is_registered_once_for_contact_validate(self):
		self.assertEqual(
			hooks.doc_events["Contact"]["validate"].count("platform_core.party.check_contact_name"), 1
		)


if __name__ == "__main__":
	unittest.main()
