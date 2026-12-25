# SPDX-License-Identifier: MIT
"""CC-39: a move to a smaller plan checks the plan's member limit.

Expected behaviour comes from task CC-39:

- CC-39-A: the company reduces its members to two and selects the two member plan. The two members stay
  and the plan change is accepted.
- CC-39-B: the company has three active members and selects the same plan. The answer asks to remove
  one membership. Nobody is removed automatically.

The test company is a trial company with three active members. Each company has its own Frappe site; the
site setting `keycloak_organization_id` names the company. The target plan carries `max_members: 2` in
`platform_subscriptions.<app>.plans.<plan>`. The tests call the product where the panel calls it: the
whitelisted method `platform_core.subscription.select_plan`. Frappe is not installed here, so a small
stand-in module supplies the Frappe parts the product reads. The membership records live in memory.

Out of scope: the price difference between the plans.
"""

import importlib
import sys
import types
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]
APP = "example"
TARGET_PLAN = "team"
COMPANY = "test-cc39-org"
OTHER_COMPANY = "test-cc39-other-org"
ADMIN = "cc39.admin@example.test"
MEMBERS = ("cc39.admin@example.test", "cc39.member.one@example.test", "cc39.member.two@example.test")
MEMBERSHIP = "PLT Organization Membership"


class PermissionDeniedError(Exception):
	http_status_code = 403


class PlanChangeRefusedError(Exception):
	http_status_code = 417


class _Database:
	"""The part of `frappe.db` that the product reads, with membership records in memory."""

	def __init__(self):
		self.memberships = []

	def _matches(self, row, filters):
		for field, wanted in filters.items():
			if isinstance(wanted, tuple) and wanted[0] == "!=":
				if row.get(field) == wanted[1]:
					return False
			elif row.get(field) != wanted:
				return False
		return True

	def count(self, doctype, filters=None):
		if doctype != MEMBERSHIP:
			raise LookupError(f"The stand-in database has no {doctype} records.")
		return sum(1 for row in self.memberships if self._matches(row, filters or {}))

	def exists(self, doctype, filters):
		if doctype != MEMBERSHIP:
			raise LookupError(f"The stand-in database has no {doctype} records.")
		return next((row["name"] for row in self.memberships if self._matches(row, filters)), None)


def _stand_in_frappe():
	frappe = types.ModuleType("frappe")
	frappe.conf = {}
	frappe.local = types.SimpleNamespace(site="cc39.example.test", response_headers={})
	frappe.session = types.SimpleNamespace(user=ADMIN)
	frappe.db = _Database()
	frappe.cache = types.SimpleNamespace(
		get_value=lambda *args, **kwargs: None,
		set_value=lambda *args, **kwargs: None,
		delete_value=lambda *args, **kwargs: None,
	)
	frappe.get_installed_apps = lambda **kwargs: [APP]
	frappe.PermissionError = PermissionDeniedError
	frappe.ValidationError = PlanChangeRefusedError
	frappe.roles = {"Tenant Admin"}
	frappe.get_roles = lambda user=None: sorted(frappe.roles)
	frappe._ = lambda text: text

	def throw(message, exception=PlanChangeRefusedError):
		raise exception(message)

	frappe.throw = throw
	frappe.whitelist = lambda **options: lambda function: function
	return frappe


class MemberLimitOnPlanChangeTest(unittest.TestCase):
	def setUp(self):
		self.frappe = _stand_in_frappe()
		self.frappe.conf.update(
			{
				"keycloak_organization_id": COMPANY,
				"platform_subscriptions": {
					APP: {
						"enabled": True,
						"plans": {
							"trial": {"features": ["overview"]},
							TARGET_PLAN: {"features": ["overview"], "max_members": 2},
						},
					}
				},
			}
		)
		for number, user in enumerate(MEMBERS):
			self.add_membership(f"cc39-m{number}", user, COMPANY)
		# A membership of another company never counts for this site.
		self.add_membership("cc39-other", "cc39.outsider@example.test", OTHER_COMPANY)
		saved = {name: sys.modules.get(name) for name in ("frappe", "frappe.rate_limiter", "requests")}
		self.addCleanup(self.restore_modules, saved)
		sys.modules["frappe"] = self.frappe
		# CC-170: the payment notice endpoint is rate limited.
		sys.modules["frappe.rate_limiter"] = types.SimpleNamespace(
			rate_limit=lambda **options: lambda function: function
		)
		# Press is not called in these tests. The plan check reads only the site configuration.
		sys.modules["requests"] = types.SimpleNamespace(post=None, RequestException=OSError)
		sys.path.insert(0, str(APP_ROOT))
		self.addCleanup(sys.path.remove, str(APP_ROOT))
		for name in ("platform_core.subscription", "platform_core.identity.site_membership"):
			sys.modules.pop(name, None)
		self.subscription = importlib.import_module("platform_core.subscription")

	@staticmethod
	def restore_modules(saved):
		for name, module in saved.items():
			if module is None:
				sys.modules.pop(name, None)
			else:
				sys.modules[name] = module
		for name in ("platform_core.subscription", "platform_core.identity.site_membership"):
			sys.modules.pop(name, None)

	def add_membership(self, name, user, organization, status="active"):
		self.frappe.db.memberships.append(
			{"name": name, "user": user, "organization": organization, "status": status}
		)

	def end_membership(self, user):
		for row in self.frappe.db.memberships:
			if row["user"] == user and row["organization"] == COMPANY:
				row["status"] = "ended"

	def active_users(self):
		return sorted(
			row["user"]
			for row in self.frappe.db.memberships
			if row["organization"] == COMPANY and row["status"] == "active"
		)

	def test_cc_39_a_two_members_keep_their_membership_and_the_plan_change_is_accepted(self):
		self.end_membership(MEMBERS[2])

		decision = self.subscription.select_plan(APP, TARGET_PLAN)

		self.assertEqual(
			decision,
			{
				"accepted": True,
				"plan": TARGET_PLAN,
				"member_limit": 2,
				"active_members": 2,
				"members_to_remove": 0,
			},
		)
		self.assertEqual(self.active_users(), sorted(MEMBERS[:2]))

	def test_cc_39_b_three_members_must_remove_one_and_nobody_is_removed(self):
		before = [dict(row) for row in self.frappe.db.memberships]

		check = self.subscription.member_limit_check(APP, TARGET_PLAN)
		self.assertEqual(
			check,
			{
				"accepted": False,
				"plan": TARGET_PLAN,
				"member_limit": 2,
				"active_members": 3,
				"members_to_remove": 1,
			},
		)
		with self.assertRaises(PlanChangeRefusedError) as refused:
			self.subscription.select_plan(APP, TARGET_PLAN)

		self.assertIn("1", str(refused.exception))
		self.assertIn("membership", str(refused.exception))
		self.assertEqual(self.frappe.db.memberships, before)
		self.assertEqual(self.active_users(), sorted(MEMBERS))

	def test_plan_without_a_member_limit_is_accepted(self):
		decision = self.subscription.select_plan(APP, "trial")
		self.assertTrue(decision["accepted"])
		self.assertIsNone(decision["member_limit"])
		self.assertEqual(decision["active_members"], 3)

	def test_unknown_plan_is_refused(self):
		with self.assertRaises(PlanChangeRefusedError):
			self.subscription.select_plan(APP, "missing")

	def test_limited_plan_is_refused_when_the_site_names_no_company(self):
		del self.frappe.conf["keycloak_organization_id"]
		with self.assertRaises(PlanChangeRefusedError):
			self.subscription.select_plan(APP, TARGET_PLAN)

	def test_member_without_admin_role_cannot_select_a_plan(self):
		self.frappe.roles = {"Website User"}
		with self.assertRaises(PermissionDeniedError):
			self.subscription.select_plan(APP, TARGET_PLAN)

	def test_guest_cannot_select_a_plan(self):
		self.frappe.session.user = "Guest"
		with self.assertRaises(PermissionDeniedError):
			self.subscription.select_plan(APP, TARGET_PLAN)

	def test_hooks_list_select_plan_for_panel_users(self):
		hooks = (APP_ROOT / "platform_core" / "hooks.py").read_text(encoding="utf-8")
		self.assertIn('"platform_core.subscription.select_plan"', hooks)


if __name__ == "__main__":
	unittest.main()
