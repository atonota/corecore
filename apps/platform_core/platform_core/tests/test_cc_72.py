# SPDX-License-Identifier: MIT
"""CC-72: a member switches safely to another company.

Each company has its own Frappe site. The site setting `keycloak_organization_id` names the company of
the site. A `PLT Organization Membership` record holds a user's membership of one company.

The member opens the site of the target company and asks to switch. The product then:

1. reads the target membership again from the database,
2. clears the context of the previous company (cached roles, the shell menu, the session field),
3. loads the menu of the new company only when the target membership is active.

Each test builds its own isolated test area:

- CC-72-A "two active memberships": the member belongs to company A and company B. The switch to B
  opens the menu of company B.
- CC-72-B "suspended target membership": the B membership is suspended. No B data is loaded.

The tests call the product where Frappe calls it: `before_request` on every request and the switch
endpoint. A temporary site provider stands in for the live sites. When Frappe is not installed, a small
stand-in module supplies the Frappe parts that the product reads. The tests need no Frappe site.
"""

import sys
import types
import unittest
from datetime import datetime
from unittest.mock import patch

# The CC-10 test owns the Frappe stand-in of the membership check. Importing it installs the stand-in
# when Frappe is missing. This test adds only the parts the switch reads.
from platform_core.tests import test_cc_10 as membership_test

REAL_FRAPPE = membership_test.REAL_FRAPPE
MEMBERSHIP = membership_test.MEMBERSHIP
_Dict = membership_test._Dict


class _Database:
	"""The part of `frappe.db` that the product reads. Each test area has its own rows."""

	def __init__(self, rows: dict):
		self.rows = rows

	def get_single_value(self, doctype, field):
		return None

	def exists(self, doctype, filters=None):
		if doctype != MEMBERSHIP:
			return None
		for name, row in self.rows.items():
			if membership_test._matches({"name": name, **row}, filters or {}):
				return name
		return None


def _install_switch_stand_in() -> None:
	frappe = sys.modules["frappe"]
	frappe.PermissionError = getattr(
		frappe, "PermissionError", type("PermissionError", (Exception,), {"http_status_code": 403})
	)
	frappe.ValidationError = getattr(
		frappe, "ValidationError", type("ValidationError", (Exception,), {"http_status_code": 417})
	)

	def throw(message, exc=None, *args, **kwargs):
		raise (exc or frappe.ValidationError)(message)

	frappe.throw = getattr(frappe, "throw", throw)
	frappe._ = getattr(frappe, "_", lambda message, context=None: message)
	shell_api = sys.modules["platform_core.shell.api"]
	shell_api.get_bootstrap = getattr(shell_api, "get_bootstrap", lambda user: {})


if not REAL_FRAPPE:
	_install_switch_stand_in()

import frappe

from platform_core.identity import company_switch, session_policy, site_membership

FIRST_COMPANY = "test-cc72-org-a"
SECOND_COMPANY = "test-cc72-org-b"
FIRST_SITE = "a-sirketi.cc72.test"
SECOND_SITE = "b-sirketi.cc72.test"
MEMBER = "cc72.uye@example.test"
SID = "cc72" + "c" * 28


class _TemporarySites:
	"""Temporary site provider: one isolated test area with its own sites and membership rows.

	No live site is created. Each site knows its company, its menu and its membership rows.
	"""

	def __init__(self, memberships: dict[str, str]):
		self.sites = {FIRST_SITE: FIRST_COMPANY, SECOND_SITE: SECOND_COMPANY}
		self.menus = {
			FIRST_COMPANY: {"sidebar": [{"label": "A Sirketi Sales"}]},
			SECOND_COMPANY: {"sidebar": [{"label": "B Sirketi Stock"}]},
		}
		self.rows = {
			f"cc72-{organization}": {"organization": organization, "user": MEMBER, "status": status}
			for organization, status in memberships.items()
		}
		self.current = FIRST_SITE
		self.events: list[tuple] = []

	def membership(self, organization: str) -> str:
		return f"cc72-{organization}"

	def organization(self) -> str:
		return self.sites[self.current]

	def bootstrap(self, user):
		self.events.append(("bootstrap", self.current, user))
		return dict(self.menus[self.organization()])


class _SessionObject:
	def __init__(self, session):
		self.session = session
		self.stored = None

	def update(self, force=False):
		self.stored = dict(self.session.data)
		return True


class _Request:
	"""A plain user request of the panel. It is not background polling."""

	def __init__(self):
		self.path = "/api/method/platform_core.api.identity.switch_company"
		self.headers = {}
		self.form = {}
		self.args = {}


class TestCC72CompanySwitch(unittest.TestCase):
	def _area(self, memberships: dict[str, str]) -> _TemporarySites:
		"""Builds one isolated test area. Nothing is shared with another test."""
		area = _TemporarySites(memberships)
		database = _Database(area.rows)
		saved = {
			name: getattr(frappe.local, name, None) for name in ("site", "session", "session_obj", "request")
		}
		self.addCleanup(self._restore, saved)
		for target, replacement in (
			("frappe.db", database),
			("frappe.clear_cache", lambda user=None, doctype=None: area.events.append(("clear_cache", user))),
			(
				"platform_core.shell.api.forget_user_bootstrap",
				lambda user: area.events.append(("forget_bootstrap", user)),
			),
			("platform_core.shell.api.get_bootstrap", area.bootstrap),
			("platform_core.identity.site_membership.site_organization", area.organization),
			("platform_core.identity.session_policy.verify_current_request", lambda after_auth=False: None),
			("platform_core.identity.session_policy.mark_activity", lambda sid, user: None),
			("platform_core.identity.session_policy._lifespan_reached", lambda: False),
			("platform_core.identity.session_policy._idle_limit_reached", lambda sid: False),
			# CC-200 refreshes cached permissions on a role change. No role changes here.
			("platform_core.identity.session_policy.refresh_access", lambda sid, user, session: False),
			(
				"platform_core.identity.session_policy.end_session",
				lambda sid, user, reason: self._end_session(area, reason),
			),
		):
			patcher = patch(target, replacement)
			patcher.start()
			self.addCleanup(patcher.stop)
		keycloak = types.ModuleType("platform_core.identity.keycloak_session")
		keycloak.ensure_active = lambda sid, session_data, renew=True: True
		patcher = patch.dict(sys.modules, {"platform_core.identity.keycloak_session": keycloak})
		patcher.start()
		self.addCleanup(patcher.stop)
		return area

	def _restore(self, saved):
		for name, saved_value in saved.items():
			setattr(frappe.local, name, saved_value)

	def _end_session(self, area, reason):
		area.events.append(("end_session", reason))
		raise frappe.SessionExpired

	def _open_site(self, area, site, previous_membership: str):
		"""The member opens the target site. The session still names the membership read before."""
		area.current = site
		frappe.local.site = site
		session_data = _Dict(
			user=MEMBER,
			creation=datetime.now().isoformat(sep=" "),
			**{
				session_policy.SITE_FIELD: site,
				session_policy.MEMBER_FIELD: MEMBER,
				site_membership.SESSION_FIELD: previous_membership,
			},
		)
		session = _Dict(sid=SID, user=MEMBER, data=session_data)
		frappe.local.session = session
		frappe.local.session_obj = _SessionObject(session)
		frappe.local.request = _Request()
		return session

	def _switch(self, organization: str) -> dict:
		"""One request to the switch endpoint: Frappe runs `before_request`, then the endpoint."""
		session_policy.before_request()
		return company_switch.switch_company(organization)

	def test_cc_72_a_two_active_memberships_open_new_company_menu(self):
		"""CC-72-A: with two active memberships the switch to B opens the menu of company B."""
		area = self._area({FIRST_COMPANY: "active", SECOND_COMPANY: "active"})
		session = self._open_site(area, SECOND_SITE, previous_membership=area.membership(FIRST_COMPANY))

		switched = self._switch(SECOND_COMPANY)

		self.assertEqual(switched["organization"], SECOND_COMPANY)
		self.assertEqual(switched["membership"], area.membership(SECOND_COMPANY))
		self.assertEqual(switched["bootstrap"], {"sidebar": [{"label": "B Sirketi Stock"}]})
		# The old company context is cleared before the new menu loads.
		self.assertEqual(
			area.events,
			[("clear_cache", MEMBER), ("forget_bootstrap", MEMBER), ("bootstrap", SECOND_SITE, MEMBER)],
		)
		# The session now names the membership read again, and the record is stored.
		self.assertEqual(session.data[site_membership.SESSION_FIELD], area.membership(SECOND_COMPANY))
		self.assertEqual(
			frappe.local.session_obj.stored[site_membership.SESSION_FIELD], area.membership(SECOND_COMPANY)
		)

	def test_cc_72_b_suspended_target_membership_loads_no_target_data(self):
		"""CC-72-B: a suspended B membership loads no data of company B."""
		area = self._area({FIRST_COMPANY: "active", SECOND_COMPANY: "suspended"})
		self._open_site(area, SECOND_SITE, previous_membership=area.membership(SECOND_COMPANY))

		# The request path refuses the open session at once.
		with self.assertRaises(frappe.SessionExpired):
			self._switch(SECOND_COMPANY)
		self.assertNotIn("bootstrap", [event[0] for event in area.events])

		# The endpoint itself reads the membership again and refuses too.
		area.events.clear()
		session = self._open_site(area, SECOND_SITE, previous_membership=area.membership(SECOND_COMPANY))
		with self.assertRaises(frappe.PermissionError):
			company_switch.switch_company(SECOND_COMPANY)
		self.assertEqual(area.events, [("clear_cache", MEMBER), ("forget_bootstrap", MEMBER)])
		self.assertEqual(session.data[site_membership.SESSION_FIELD], "")

	def test_switch_to_company_of_another_site_is_refused(self):
		"""The B site never loads company A, even for an active A member."""
		area = self._area({FIRST_COMPANY: "active", SECOND_COMPANY: "active"})
		self._open_site(area, SECOND_SITE, previous_membership=area.membership(SECOND_COMPANY))

		with self.assertRaises(frappe.PermissionError):
			company_switch.switch_company(FIRST_COMPANY)
		self.assertEqual(area.events, [])

	def test_switch_needs_an_organization_text(self):
		area = self._area({SECOND_COMPANY: "active"})
		self._open_site(area, SECOND_SITE, previous_membership="")

		for wrong in (None, "", "   ", ["test-cc72-org-b"]):
			with self.subTest(organization=wrong), self.assertRaises(frappe.ValidationError):
				company_switch.switch_company(wrong)
		self.assertEqual(area.events, [])


if __name__ == "__main__":
	unittest.main()
