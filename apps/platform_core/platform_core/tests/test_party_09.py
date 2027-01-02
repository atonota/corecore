# SPDX-License-Identifier: MIT
"""PARTY-09 (CC-P597): a customer reaches the portal through an IDPass invitation.

Expected behaviour comes from the task:

- A: before the invited person accepts, the Contact has no portal access (no linked user).
- B: one invitation opens one membership. A second sign-in or invitation adds no second link.
- No employee (desk) user is linked and no role is given. IDPass is the account source.

The invitation enters through the open SDK contract (`platform_core.sdk.invite_to_portal`).
The acceptance enters through the `on_session_creation` hook that `hooks.py` lists. The real
`platform_core.party_portal` code runs. Each company site is an in-memory stand-in and the
IDPass invitation (`user_admin.invite_user`) is a recording stand-in. Every person is made up.
"""

import ast
import copy
import importlib
import sys
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ROLE_DOCTYPE = "PLT Party Role"
CLERK = "party09.clerk@example.test"
VIEWER = "party09.viewer@example.test"
ADA = "party09.ada@example.test"


class _ValidationError(Exception):
	pass


class _PermissionError(Exception):
	pass


if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))
sdk = importlib.import_module("platform_core.sdk")
identity_package = importlib.import_module("platform_core.identity")


class FakeDb:
	def __init__(self, site):
		self.site = site

	def _match(self, doctype, filters):
		rows = self.site.tables.get(doctype, {}).values()
		if isinstance(filters, str):
			return [row for row in rows if row["name"] == filters]
		return [row for row in rows if all(row.get(key) == want for key, want in filters.items())]

	def exists(self, doctype, filters):
		if doctype == "DocType":
			return filters in self.site.tables
		return bool(self._match(doctype, filters))

	def get_value(self, doctype, filters, field):
		rows = self._match(doctype, filters)
		return rows[0].get(field) if rows else None

	def set_value(self, doctype, name, field, field_value, **kwargs):
		self.site.writes += 1
		self.site.tables[doctype][name][field] = field_value


class FakeSite:
	"""One company site with its Contacts, users and IDPass identity links."""

	def __init__(self, company):
		self.company = company
		self.session = types.SimpleNamespace(user=CLERK)
		self.tables = {"Contact": {}, ROLE_DOCTYPE: {}, "User": {}, "PLT Identity Link": {}}
		self.writes = 0
		self.db = FakeDb(self)
		self.invitations = []

	def add_person(self, name, email, customer=True):
		self.tables["Contact"][name] = {"name": name, "first_name": name, "email_id": email}
		if customer:
			with on_site(self) as portal:
				row = portal.role_record_name(name, "Customer")
			self.tables[ROLE_DOCTYPE][row] = {"name": row, "contact": name, "role": "Customer"}

	def add_user(self, email, user_type="Website User", idpass=True):
		self.tables["User"][email] = {"name": email, "user_type": user_type, "roles": []}
		if idpass:
			self.tables["PLT Identity Link"][email] = {"name": email, "user": email}

	def has_permission(self, doctype, right, doc=None):
		if doc is not None and doc not in self.tables.get(doctype, {}):
			return False
		return self.session.user == CLERK

	def get_doc(self, doctype, name=None):
		if isinstance(doctype, dict):
			return FakeRow(self, doctype)
		return FakeRow(self, copy.deepcopy(self.tables[doctype][name]))

	def get_all(self, doctype, filters=None, fields=None, **kwargs):
		return [{key: row.get(key) for key in fields} for row in self.db._match(doctype, filters or {})]

	def throw(self, message, exc=_ValidationError):
		raise exc(message)

	def invite_user(self, email, first_name=None, last_name=None, dry_run=None, preview_digest=None):
		self.invitations.append((email, dry_run, preview_digest))
		return {"dry_run": bool(dry_run), "subject": None, "previews": []}


class FakeRow(dict):
	def __init__(self, site, fields):
		super().__init__(fields)
		self.site = site

	def db_insert(self):
		self.site.tables[self["doctype"]][self["name"]] = dict(self)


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
	idpass = types.SimpleNamespace(invite_user=site.invite_user)
	with patch.dict(sys.modules, {"frappe": FRAPPE, "platform_core.identity.user_admin": idpass}):
		party = importlib.import_module("platform_core.party")
		portal = importlib.import_module("platform_core.party_portal")
		with (
			patch.object(identity_package, "user_admin", idpass, create=True),
			patch.object(party, "frappe", FRAPPE),
			patch.object(party, "_", FRAPPE._),
			patch.object(portal, "frappe", FRAPPE),
			patch.object(portal, "_", FRAPPE._),
		):
			yield portal


def session_hook():
	"""The `on_session_creation` entry of `hooks.py` that belongs to the portal invitation."""
	tree = ast.parse((PACKAGE / "hooks.py").read_text())
	for node in tree.body:
		if isinstance(node, ast.Assign) and node.targets[0].id == "on_session_creation":
			paths = [path for path in ast.literal_eval(node.value) if "party_portal" in path]
			module, function = paths[0].rsplit(".", 1)
			return module, function
	raise AssertionError("on_session_creation is missing")


class TestParty09(unittest.TestCase):
	def setUp(self):
		self.site, self.other_site = FakeSite("party_09 company A"), FakeSite("party_09 company B")
		for site in (self.site, self.other_site):
			site.add_person("Ada Demir", ADA)
			site.add_user(ADA)

	def invite(self, site, contact, dry_run=False):
		with on_site(site):
			return sdk.invite_to_portal(contact, dry_run, None if dry_run else "a" * 64)

	def sign_in(self, site, user):
		module, function = session_hook()
		site.session.user = user
		with on_site(site):
			return getattr(importlib.import_module(module), function)(types.SimpleNamespace(user=user))

	def linked_user(self, site, contact="Ada Demir"):
		return site.tables["Contact"][contact].get("user")

	def test_no_portal_access_before_acceptance(self):
		self.assertEqual(self.sign_in(self.site, ADA), None)
		self.site.session.user = CLERK
		self.assertTrue(self.invite(self.site, "Ada Demir", dry_run=True)["dry_run"])
		self.assertEqual(self.site.tables[ROLE_DOCTYPE].keys() - {self.role_row("Customer")}, set())
		self.invite(self.site, "Ada Demir")
		self.assertEqual(self.site.invitations, [(ADA, True, None), (ADA, False, "a" * 64)])
		# The invitation is stored, but the Contact has no user until the person signs in.
		self.assertIn(self.role_row("Portal Invitation"), self.site.tables[ROLE_DOCTYPE])
		self.assertIsNone(self.linked_user(self.site))
		access = self.sign_in(self.site, ADA)
		self.assertEqual((access.contact, access.user), ("Ada Demir", ADA))
		self.assertEqual(self.linked_user(self.site), ADA)
		# No employee account, no password and no role: the user stays as IDPass made it.
		self.assertEqual(self.site.tables["User"][ADA], {"name": ADA, "user_type": "Website User", "roles": []})
		# Only a customer is invited. The other company's site is not touched.
		self.site.add_person("Bora Kaya", "party09.bora@example.test", customer=False)
		self.site.session.user = CLERK
		with self.assertRaises(_ValidationError):
			self.invite(self.site, "Bora Kaya")
		self.assertEqual(len(self.site.invitations), 2)
		self.assertIsNone(self.sign_in(self.other_site, ADA))
		self.assertIsNone(self.linked_user(self.other_site))

	def test_one_invitation_opens_one_membership(self):
		self.invite(self.site, "Ada Demir")
		first = self.sign_in(self.site, ADA)
		self.assertEqual(self.sign_in(self.site, ADA), first)
		self.assertEqual(self.site.writes, 1)
		self.site.session.user = CLERK
		with self.assertRaises(_ValidationError):
			self.invite(self.site, "Ada Demir")
		self.assertEqual(len(self.site.invitations), 1)
		# A second Contact with the same address is not linked to the same IDPass user.
		self.site.add_person("Ada Demir 2", ADA)
		self.invite(self.site, "Ada Demir 2")
		self.assertEqual(self.sign_in(self.site, ADA), first)
		self.assertIsNone(self.linked_user(self.site, "Ada Demir 2"))
		# An employee (desk) account or an account without IDPass never gets the link.
		for email, user_type, idpass in (
			("party09.desk@example.test", "System User", True),
			("party09.local@example.test", "Website User", False),
		):
			self.other_site.add_person(email, email)
			self.other_site.add_user(email, user_type, idpass)
			self.other_site.session.user = CLERK
			self.invite(self.other_site, email)
			self.assertIsNone(self.sign_in(self.other_site, email))
			self.assertIsNone(self.linked_user(self.other_site, email))
		self.assertEqual(self.other_site.writes, 0)

	def test_invitation_ends_with_the_customer_role(self):
		"""PARTY-08 (CC-P596) can end the customer role; the old invitation then opens nothing."""
		self.invite(self.site, "Ada Demir")
		self.site.tables[ROLE_DOCTYPE].pop(self.role_row("Customer"))
		self.assertIsNone(self.sign_in(self.site, ADA))
		self.assertIsNone(self.linked_user(self.site))

	def test_invitation_needs_contact_write_right(self):
		for site in (self.site, self.other_site):
			before = copy.deepcopy(site.tables)
			for user in (VIEWER, "Guest"):
				site.session.user = user
				with self.assertRaises(_PermissionError):
					self.invite(site, "Ada Demir")
			self.assertEqual((site.tables, site.invitations), (before, []))

	def role_row(self, role):
		with on_site(self.site) as portal:
			return portal.role_record_name("Ada Demir", role)


if __name__ == "__main__":
	unittest.main()
