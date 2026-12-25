# SPDX-License-Identifier: AGPL-3.0
"""CC-32: a team admin cancels a pending invitation, and its link no longer opens a membership.

The owner of company S1 makes two invitation links for two addresses. The owner picks one of them
from the invitation list of S1 and cancels it. Press marks only that invitation as "Cancelled". The
cancelled link adds no member. The other link still works once for its own address.

The tests call the customer methods where the browser calls them (`press_tr.api.team`). The session
checks of `press_tr.press_identity.customer` and the Press `Team` controller are outside this task.
The tests answer for them with small stand-ins. The tests need no Frappe site.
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
FIRST = "birinci.s1@example.test"
SECOND = "ikinci.s1@example.test"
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
		row = {
			"name": name,
			"status": "Pending",
			"used_by": None,
			"used_at": None,
			"cancelled_by": None,
			"cancelled_at": None,
			"creation": datetime(2026, 12, 23, 12, len(self.store.invitations)),
		}
		row.update({field: field_value for field, field_value in self.values.items() if field != "doctype"})
		self.store.invitations[name] = row
		self.name = name
		return self


class _Store:
	"""An in-memory database with the rows that the invitation code reads and writes."""

	def __init__(self):
		self.teams = {COMPANY: _Team(self, COMPANY, OWNER), OTHER_COMPANY: _Team(self, OTHER_COMPANY, OTHER_OWNER)}
		self.members = {COMPANY: [OWNER], OTHER_COMPANY: [OTHER_OWNER]}
		self.users = {email: {"name": email, "email": email} for email in (OWNER, FIRST, SECOND, OTHER_OWNER)}
		# Press links an identity only after Keycloak sent `email_verified: true` (identity.bind_identity).
		self.links = {email: f"link-{email}" for email in (OWNER, FIRST, SECOND, OTHER_OWNER)}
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

	def get_all(self, doctype, filters=None, fields=None, order_by=None, limit=None):
		_expect(doctype == "PTR Team Invitation", doctype)
		rows = [row for row in reversed(list(self.invitations.values())) if _matches(row, filters or {})]
		return [_Dict({field: row.get(field) for field in fields}) for row in rows][:limit]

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
	frappe.get_all = store.get_all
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
class TestCC32CancelPendingInvitation(unittest.TestCase):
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

	def pick(self, email):
		"""The owner picks the invitation of `email` from the invitation list of the own company."""
		self.as_user(OWNER)
		rows = self.team_api.list_invitations()["invitations"]
		(row,) = [row for row in rows if row["email"] == email]
		return row

	def cancel(self, user, invitation):
		self.as_user(user)
		return self.team_api.cancel_invitation(invitation)

	def open_link(self, user, key):
		self.as_user(user)
		return self.team_api.accept_invitation(key)

	def test_cc_32_a_cancelled_invitation_link_opens_no_membership(self):
		first_key = self.invite(FIRST)
		self.invite(SECOND)
		first = self.pick(FIRST)
		self.assertEqual(first["status"], "Pending")
		before = {team: list(members) for team, members in self.store.members.items()}

		self.assertEqual(self.cancel(OWNER, first["invitation"]), {"invitation": first["invitation"], "status": "Cancelled"})

		self.assertEqual(self.pick(FIRST)["status"], "Cancelled", "The list shows the invitation as cancelled.")
		row = self.store.invitations[first["invitation"]]
		self.assertEqual(row["cancelled_by"], OWNER)
		self.assertIsNotNone(row["cancelled_at"])
		with self.assertRaises(_PermissionError):
			self.open_link(FIRST, first_key)
		self.assertEqual(self.store.members, before, "The cancelled link adds no member.")
		self.assertEqual(row["status"], "Cancelled")
		self.assertIsNone(row["used_by"])
		with self.assertRaises(_PermissionError):
			self.cancel(OWNER, first["invitation"])

	def test_cc_32_b_other_invitation_stays_valid_and_opens_one_membership(self):
		first_key = self.invite(FIRST)
		second_key = self.invite(SECOND)
		self.cancel(OWNER, self.pick(FIRST)["invitation"])

		self.assertEqual(self.pick(SECOND)["status"], "Pending", "The other invitation is not cancelled.")
		self.assertEqual(self.open_link(SECOND, second_key), {"team": COMPANY})

		self.assertEqual(self.store.members[COMPANY], [OWNER, SECOND])
		self.assertEqual(self.store.members[OTHER_COMPANY], [OTHER_OWNER])
		self.assertEqual((self.pick(FIRST)["status"], self.pick(SECOND)["status"]), ("Cancelled", "Used"))
		with self.assertRaises(_PermissionError):
			self.open_link(FIRST, first_key)
		self.assertEqual(self.store.members[COMPANY], [OWNER, SECOND])

	def test_admin_of_another_company_cannot_see_or_cancel_the_invitation(self):
		key = self.invite(FIRST)
		invitation = self.pick(FIRST)["invitation"]

		self.as_user(OTHER_OWNER)
		self.assertEqual(self.team_api.list_invitations(), {"invitations": []})
		for target in (invitation, "inv-unknown", "", None, 42, ["inv-1"]):
			with self.subTest(target=target), self.assertRaises(_PermissionError):
				self.cancel(OTHER_OWNER, target)

		self.assertEqual(self.store.invitations[invitation]["status"], "Pending")
		self.assertEqual(self.open_link(FIRST, key), {"team": COMPANY})

	def test_used_invitation_cannot_be_cancelled(self):
		key = self.invite(FIRST)
		self.open_link(FIRST, key)
		invitation = self.pick(FIRST)["invitation"]
		with self.assertRaises(_PermissionError):
			self.cancel(OWNER, invitation)
		self.assertEqual(self.store.invitations[invitation]["status"], "Used")
		self.assertEqual(self.store.members[COMPANY], [OWNER, FIRST], "Cancelling does not remove a member.")

	def test_list_shows_no_key_or_digest(self):
		key = self.invite(FIRST)
		(row,) = self.team_api.list_invitations()["invitations"]
		self.assertEqual(set(row), {"invitation", "email", "status", "created_at"})
		self.assertNotIn(key, row.values())
		self.assertNotIn(self.store.invitations[row["invitation"]]["key_digest"], row.values())


if __name__ == "__main__":
	unittest.main()
