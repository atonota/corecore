# SPDX-License-Identifier: MIT
"""CC-P673 (Utopia HYB-HR06): an approved HRMS separation asks idpass to end one membership.

- CC-P673-A: a submitted `Employee Separation` lists a revocation request only for the membership of
  the site's organisation. Its status follows the record `identity-sync` derives from idpass.
- CC-P673-B: a future-dated, draft or cancelled separation asks nothing. Other memberships stay.

Tests enter through the SDK path of `call_action` on CC-P660 tenant stand-ins. No network is used.
"""

import importlib
import types
import unittest
from datetime import date
from unittest.mock import patch

from platform_core.tests.test_cc_p660 import call_module, hr_site

MODULE = "hrms_bridge.separation"
ACTION = "separation_revocations"
TODAY = "2027-01-02"
MANAGER = "hr.manager@ornek.test"


def _matches(row: dict, filters: dict) -> bool:
	for field, expected in filters.items():
		actual = row.get(field)
		if isinstance(expected, tuple):
			_operator, bound = expected  # the adapter sends only "<="
			if actual is None or str(actual) > str(bound):
				return False
		elif actual != expected:
			return False
	return True


def separation_site(organization, separations=(), employees=None, memberships=(), user=MANAGER, roles=None):
	"""One tenant with HRMS separations, employees and idpass-derived membership records."""
	site = hr_site(user=user, config={"keycloak_organization_id": organization})
	roles = {MANAGER: ["System Manager", "HR Manager"], "hr.user@ornek.test": ["HR User"]} if roles is None else roles
	site.memberships = [dict(row) for row in memberships]
	tables = {"Employee Separation": [dict(row) for row in separations], "PLT Organization Membership": site.memberships}

	def get_all(doctype, filters=None, fields=None, order_by=None, **_kw):
		rows = [row for row in tables.get(doctype, []) if _matches(row, filters or {})]
		return [types.SimpleNamespace(**{field: row.get(field) for field in fields}) for row in rows]

	def exists(doctype, filters):
		found = [row for row in tables.get(doctype, []) if _matches(row, filters)]
		return found[0]["name"] if found else None

	def get_value(doctype, name, field):
		return (employees or {}).get(name, {}).get(field) if doctype == "Employee" else None

	site.get_all = get_all
	site.db = types.SimpleNamespace(exists=exists, get_value=get_value)
	site.get_roles = lambda name=None: roles.get(name or site.session.user, [])
	return site


def call(site):
	utils_stand_in = types.ModuleType("frappe.utils")
	utils_stand_in.nowdate = lambda: TODAY
	with patch.dict("sys.modules", {"frappe.utils": utils_stand_in}):
		return call_module(site, MODULE, ACTION)


PEOPLE = {"EMP-1": "leaver", "EMP-2": "future", "EMP-3": "cancelled", "EMP-4": "draft"}
EMPLOYEES = {employee: {"user_id": f"{person}@ornek.test"} for employee, person in PEOPLE.items()}
SEPARATIONS = [
	{"name": "SEP-1", "employee": "EMP-1", "boarding_begins_on": date(2027, 1, 1), "docstatus": 1},
	{"name": "SEP-2", "employee": "EMP-2", "boarding_begins_on": date(2027, 2, 1), "docstatus": 1},
	{"name": "SEP-3", "employee": "EMP-3", "boarding_begins_on": date(2026, 12, 20), "docstatus": 2},
	{"name": "SEP-4", "employee": "EMP-4", "boarding_begins_on": date(2026, 12, 20), "docstatus": 0},
]


def membership(name, user, organization, status="active"):
	return {"name": name, "user": user, "organization": organization, "status": status}


MEMBERSHIPS_A = [
	*(membership(f"MEM-A-{i}", EMPLOYEES[f"EMP-{i}"]["user_id"], "org-a") for i in range(1, 5)),
	membership("MEM-B-9", "leaver@ornek.test", "org-b"),
]


class TestApprovedSeparationRequestsRevocation(unittest.TestCase):
	"""CC-P673-A."""

	def test_cc_p673_a_approved_separation_requests_revocation_for_site_organization_only(self):
		site_a = separation_site("org-a", SEPARATIONS, EMPLOYEES, MEMBERSHIPS_A)
		self.assertEqual(
			call(site_a),
			{
				"organization": "org-a",
				"requests": [
					{"separation": "SEP-1", "organization": "org-a", "membership": "MEM-A-1", "status": "requested"}
				],
			},
		)
		site_b = separation_site("org-b", (), EMPLOYEES, [membership("MEM-B-1", "leaver@ornek.test", "org-b")])
		self.assertEqual(call(site_b), {"organization": "org-b", "requests": []})

	def test_cc_p673_a_request_status_follows_idpass_membership(self):
		site = separation_site("org-a", SEPARATIONS, EMPLOYEES, MEMBERSHIPS_A)
		self.assertEqual(call(site)["requests"][0]["status"], "requested")
		# identity-sync ends the record after idpass removed the member.
		site.memberships[0]["status"] = "ended"
		self.assertEqual(call(site)["requests"][0]["status"], "completed")

	def test_cc_p673_a_only_system_manager_reads_requests(self):
		for user in ("hr.user@ornek.test", "Guest"):
			with self.subTest(user=user), self.assertRaises(PermissionError):
				call(separation_site("org-a", SEPARATIONS, EMPLOYEES, MEMBERSHIPS_A, user=user))
		hooks = importlib.import_module("hrms_bridge.hooks")
		declared = {entry["name"]: entry for entry in hooks.sdk_modules}
		self.assertEqual(declared["separation"]["actions"], [ACTION])


class TestSeparationBoundaries(unittest.TestCase):
	"""CC-P673-B."""

	def test_cc_p673_b_future_cancelled_or_draft_separation_requests_nothing(self):
		site = separation_site("org-a", SEPARATIONS[1:], EMPLOYEES, MEMBERSHIPS_A)
		self.assertEqual(call(site)["requests"], [])
		# The future separation asks for revocation once its date arrives.
		arrived = [{**SEPARATIONS[1], "boarding_begins_on": date(2027, 1, 2)}]
		self.assertEqual(
			[row["membership"] for row in call(separation_site("org-a", arrived, EMPLOYEES, MEMBERSHIPS_A))["requests"]],
			["MEM-A-2"],
		)

	def test_cc_p673_b_other_memberships_and_sites_are_untouched(self):
		site = separation_site("org-a", SEPARATIONS, EMPLOYEES, MEMBERSHIPS_A)
		before = [dict(row) for row in site.memberships]
		requests = call(site)["requests"]
		self.assertEqual(site.memberships, before)
		self.assertNotIn("MEM-B-9", [row["membership"] for row in requests])
		# No site organisation, no employee user or no membership of the site organisation: no request.
		self.assertEqual(call(separation_site("", SEPARATIONS, EMPLOYEES, MEMBERSHIPS_A))["requests"], [])
		self.assertEqual(call(separation_site("org-a", SEPARATIONS, {}, MEMBERSHIPS_A))["requests"], [])
		self.assertEqual(call(separation_site("org-c", SEPARATIONS, EMPLOYEES, MEMBERSHIPS_A))["requests"], [])


if __name__ == "__main__":
	unittest.main()
