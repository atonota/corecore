# SPDX-License-Identifier: AGPL-3.0
"""CC-08: a team invitation opens one membership, once, for one address.

The owner of company S1 makes one invitation for one email address. Press keeps a digest of the
invitation key, the team and the address. A signed-in person opens the invitation link. Press then
checks the verified address of the session user: the user must have a Keycloak identity link, and
Press creates such a link only for a verified email. The membership and the "Used" mark are written
in the same request. A wrong address, an unverified user or a second use adds no member.

The tests call the two customer methods where the browser calls them (`press_tr.api.team`). The
session checks of `press_tr.press_identity.customer` and the Press `Team` controller are outside
this task. The tests answer for them with small stand-ins. The tests need no Frappe site.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
REAL_FRAPPE = importlib.util.find_spec("frappe") is not None

COMPANY = "team-s1"
OTHER_COMPANY = "team-s2"
OWNER = "sahip.s1@example.test"
INVITED = "davetli.s1@example.test"
WRONG = "baska.s1@example.test"
UNVERIFIED = "dogrulanmamis.s1@example.test"
OTHER_OWNER = "sahip.s2@example.test"


class _Dict(dict):
	def __getattr__(self, name):
		return self.get(name)


class _PermissionError(Exception):
	http_status_code = 403


class _ValidationError(Exception):
	http_status_code = 417


class _Team:
	"""The part of the Press `Team` document that adds a member."""

	def __init__(self, store, name, owner):
		self.store, self.name, self.user, self.enabled = store, name, owner, 1

	@property
	def team_members(self):
		return [_Dict(user=user) for user in self.store.members[self.name]]

	def create_user_for_member(self, email, press_roles=None, skip_validations=False):
		self.store.members[self.name].append(email)


class _Invitation:
	def __init__(self, store, values):
		self.store, self.values = store, dict(values)

	def insert(self, ignore_permissions=False):
		name = f"inv-{len(self.store.invitations) + 1}"
		row = {"name": name, "status": "Pending", "used_by": None, "used_at": None}
		row.update({field: field_value for field, field_value in self.values.items() if field != "doctype"})
		self.store.invitations[name] = row
		self.name = name
		return self


class _Store:
	"""An in-memory database with the rows that the invitation code reads and writes."""

	def __init__(self):
		self.teams = {COMPANY: _Team(self, COMPANY, OWNER), OTHER_COMPANY: _Team(self, OTHER_COMPANY, OTHER_OWNER)}
		self.members = {COMPANY: [OWNER], OTHER_COMPANY: [OTHER_OWNER]}
		self.users = {email: {"name": email, "email": email} for email in (OWNER, INVITED, WRONG, UNVERIFIED)}
		# Press links an identity only after Keycloak sent `email_verified: true` (identity.bind_identity).
		self.links = {email: f"link-{email}" for email in (OWNER, INVITED, WRONG)}
		self.invitations = {}
		self.locked = []

	def get_value(self, doctype, filters, fields=None, as_dict=False, for_update=False):
		if doctype == "PTR Team Invitation":
			if for_update:
				self.locked.append(filters)
			rows = [row for row in self.invitations.values() if _matches(row, filters)]
		elif doctype == "PTR Identity Link":
			rows = [{"name": name, "user": user} for user, name in self.links.items() if _matches({"user": user}, filters)]
		elif doctype == "User":
			rows = [row for name, row in self.users.items() if _matches(row, filters if isinstance(filters, dict) else {"name": filters})]
		elif doctype == "Team":
			team = self.teams.get(filters)
			rows = [{"name": team.name, "enabled": team.enabled, "user": team.user}] if team else []
		else:
			raise AssertionError(doctype)
		if not rows:
			return None
		row = rows[0]
		if isinstance(fields, (list, tuple)):
			return _Dict({field: row.get(field) for field in fields}) if as_dict else tuple(row.get(field) for field in fields)
		return row.get(fields or "name")

	def exists(self, doctype, filters):
		return self.get_value(doctype, filters) is not None

	def set_value(self, doctype, name, values):
		_expect(doctype == "PTR Team Invitation", doctype)
		self.invitations[name].update(values)

	def get_doc(self, doctype, name=None, for_update=False):
		if isinstance(doctype, dict):
			_expect(doctype["doctype"] == "PTR Team Invitation", doctype)
			return _Invitation(self, doctype)
		_expect(doctype == "Team", doctype)
		return self.teams[name]


def _expect(condition, detail):
	"""The stand-in serves only the rows of this task. Any other call is a test error."""
	if not condition:
		raise AssertionError(detail)


def _matches(row, filters):
	return all(row.get(field) == expected for field, expected in filters.items())


class _Session:
	user = OWNER


def _install_stand_ins(store, session):
	frappe = types.ModuleType("frappe")
	frappe.PermissionError = _PermissionError
	frappe.ValidationError = _ValidationError
	frappe._dict = _Dict
	frappe.db = store
	frappe.session = session
	frappe.get_doc = store.get_doc
	frappe.whitelist = lambda **kwargs: (lambda function: function)
	frappe._ = lambda message, context=None: message

	def throw(message, exception=_ValidationError):
		raise exception(message)

	frappe.throw = throw
	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.now_datetime = lambda: datetime(2026, 12, 23, 13, 0, 0)
	frappe.utils = frappe_utils

	# The session checks of the customer methods. The real ones read the browser session.
	customer = types.ModuleType("press_tr.press_identity.customer")
	customer.team_admin = lambda allowed: store.teams[COMPANY if session.user == OWNER else OTHER_COMPANY]
	customer.signed_in_customer = lambda allowed: _Dict(user=session.user)
	customer.limit_user_requests = lambda command, limit, seconds: None
	disposable = types.ModuleType("press_tr.press_identity.disposable_email")
	disposable.reject_disposable = lambda email: None
	previews = types.ModuleType("press_tr.press_identity.invitations")
	previews.preview_invitation = lambda *args: {}
	identity = types.ModuleType("press_tr.press_identity.identity")
	identity.IDENTITY_LINK = "PTR Identity Link"

	@contextmanager
	def as_press_user(user, allow_disabled=False):
		yield

	identity.as_press_user = as_press_user
	# The package file of `press_tr.api` loads the sign-in methods. Only `team` is under test.
	api = types.ModuleType("press_tr.api")
	api.__path__ = [str(APP / "press_tr" / "api")]
	return {
		"press_tr.api": api,
		"frappe": frappe,
		"frappe.utils": frappe_utils,
		"press_tr.press_identity.customer": customer,
		"press_tr.press_identity.disposable_email": disposable,
		"press_tr.press_identity.invitations": previews,
		"press_tr.press_identity.identity": identity,
	}


@unittest.skipIf(REAL_FRAPPE, "The stand-ins replace Frappe. The bench suite covers the real stack.")
class TestCC08SingleUseInvitation(unittest.TestCase):
	def setUp(self):
		self.store, self.session = _Store(), _Session()
		saved = dict(sys.modules)
		self.addCleanup(lambda: (sys.modules.clear(), sys.modules.update(saved)))
		sys.path.insert(0, str(APP))
		self.addCleanup(sys.path.remove, str(APP))
		for name in [name for name in sys.modules if name.startswith("press_tr")]:
			del sys.modules[name]
		sys.modules.update(_install_stand_ins(self.store, self.session))
		self.team_api = importlib.import_module("press_tr.api.team")

	def as_user(self, user):
		self.session.user = user

	def invite(self, email):
		self.as_user(OWNER)
		return self.team_api.create_invitation(email)["key"]

	def open_link(self, user, key):
		self.as_user(user)
		return self.team_api.accept_invitation(key)

	def test_cc_08_a_invited_address_joins_only_the_target_company(self):
		key = self.invite(INVITED)
		(invitation,) = self.store.invitations.values()
		self.assertEqual((invitation["team"], invitation["email"]), (COMPANY, INVITED))
		self.assertNotIn(key, invitation.values(), "Press keeps only a digest of the invitation key.")

		self.assertEqual(self.open_link(INVITED, key), {"team": COMPANY})

		self.assertEqual(self.store.members[COMPANY].count(INVITED), 1)
		self.assertNotIn(INVITED, self.store.members[OTHER_COMPANY])
		self.assertEqual((invitation["status"], invitation["used_by"]), ("Used", INVITED))
		self.assertIsNotNone(invitation["used_at"])
		self.assertTrue(self.store.locked, "The invitation row is locked before it is used.")

	def test_cc_08_b_wrong_address_or_second_use_adds_no_member(self):
		key = self.invite(INVITED)
		(invitation,) = self.store.invitations.values()
		before = {team: list(members) for team, members in self.store.members.items()}

		for user in (WRONG, UNVERIFIED):
			with self.subTest(user=user), self.assertRaises(_PermissionError):
				self.open_link(user, key)
		self.assertEqual(self.store.members, before)
		self.assertEqual(invitation["status"], "Pending", "A refused attempt does not spend the invitation.")

		self.assertEqual(self.open_link(INVITED, key), {"team": COMPANY})
		after_first_use = {team: list(members) for team, members in self.store.members.items()}
		for user in (INVITED, WRONG):
			with self.subTest(second_use=user), self.assertRaises(_PermissionError):
				self.open_link(user, key)
		self.assertEqual(self.store.members, after_first_use)
		self.assertEqual(self.store.members[COMPANY].count(INVITED), 1)
		self.assertEqual(invitation["used_by"], INVITED)

	def test_unknown_or_malformed_key_adds_no_member(self):
		self.invite(INVITED)
		before = {team: list(members) for team, members in self.store.members.items()}
		for key in ("x" * 43, "", None, 42, "a" * 500):
			with self.subTest(key=key), self.assertRaises(_PermissionError):
				self.open_link(INVITED, key)
		self.assertEqual(self.store.members, before)

	def test_invitation_takes_one_valid_address(self):
		for email in ("", "no-at-sign", "a@b@c", None, ["x@example.test"]):
			with self.subTest(email=email), self.assertRaises(_ValidationError):
				self.invite(email)
		self.assertEqual(self.store.invitations, {})
		self.invite("  Davetli.S1@Example.Test ")
		(invitation,) = self.store.invitations.values()
		self.assertEqual(invitation["email"], INVITED)


if __name__ == "__main__":
	unittest.main()
