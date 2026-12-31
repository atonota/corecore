# SPDX-License-Identifier: AGPL-3.0
"""CC-P764. Exercise the closure auth hook with CC-30's in-memory Press and invented sites."""

import ast
import secrets
import sys
import unittest
from datetime import datetime, time, timedelta
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import test_cc_30 as base

from press_tr.press_identity.test_organization_closure import SiteBackupAccessTests

MEMBER = "shared@example.test"
SITE = "a.test"


class ClosureBackupAccessTest(SiteBackupAccessTests, unittest.TestCase):
	close_event = base.OrganizationClosureTest.close_event

	def setUp(self):
		base.OrganizationClosureTest.setUp(self)
		self.site = SimpleNamespace(team="team-a", status="Suspended")
		self.framework.db.get_single_value = lambda dt, field: 32
		self.framework.db.get_value = self.get_value
		self.framework.get_all = self.get_all
		self.backups = []
		self.close_event("org-a")
		self.record = self.press.records["closure-1"]
		self.framework.session.user = MEMBER
		self.framework.session.sid = "sid-shared"
		self.framework.session.data = {"csrf_token": secrets.token_urlsafe()}
		self.headers = {"X-Frappe-CSRF-Token": self.framework.session.data["csrf_token"]}
		identity = ModuleType("press_tr.press_identity.deletion")
		identity.human_identity = Mock()
		sys.modules[identity.__name__] = identity
		self.human_identity = identity.human_identity
		base.load("press_tr.press_identity.customer", base.APP / "press_identity" / "customer.py")
		self.roles = ModuleType("press.utils")
		self.roles.is_admin_user = Mock(return_value=False)
		self.roles.is_team_owner = lambda team: self.press.teams[team]["user"] == self.framework.session.user
		sys.modules["press.utils"] = self.roles
		site_api = ModuleType("press.api.site")
		self.list_copies = site_api.backups = Mock(return_value=[])
		self.list_copies.__module__ = "press.api.site"
		self.list_copies.__name__ = "backups"
		sys.modules["press.api.site"] = site_api
		policy = ModuleType("press_tr.press_identity.request_policy")
		policy.API_PREFIXES = ("/api/method/", "/api/v1/method/", "/api/v2/method/")
		sys.modules[policy.__name__] = policy
		self.overrides = next(
			ast.literal_eval(node.value)
			for node in ast.parse((base.APP / "hooks.py").read_text()).body
			if isinstance(node, ast.Assign) and node.targets[0].id == "override_whitelisted_methods"
		)
		self.target("get_backup_link")

	def get_value(self, doctype, filters, *args, **kwargs):
		if doctype == "Site":
			return self.site if filters == SITE else None
		if doctype == "Site Backup":
			self.assertEqual(filters, {"site": SITE, "name": self.framework.form_dict["backup"]})
			self.assertEqual(args[0], "team")
			return next((team for name, team, _status in self.backups if name == filters["name"]), None)
		return self.press.get_value(doctype, filters, *args, **kwargs)

	def get_all(self, doctype, **kwargs):
		if doctype == "Site":
			return [SITE]
		if doctype == "Site Backup":
			filters = kwargs["filters"]
			self.assertEqual(filters["site"], SITE)
			self.assertEqual(kwargs["fields"], ["name", "team"])
			expected_names = [row["name"] for row in self.list_copies.return_value]
			self.assertEqual(filters["name"], ["in", expected_names])
			return [
				{"name": name, "team": team}
				for name, team, _availability in self.backups
				if name in expected_names
			]
		return self.press.get_all(doctype, **kwargs)

	def target(self, method):
		# request_policy has resolved the actual Press callable, independently of route spelling.
		target = SimpleNamespace(__module__="press.api.site", __name__=method)
		command = "press.api.site." + method
		self.framework.request.path = "/api/method/" + command
		if method == "backups":
			override = self.overrides.get(command)
			target = getattr(self.closure, override.rsplit(".", 1)[1]) if override else self.list_copies
		self.framework.local.press_request_target = (target, {})
		self.framework.form_dict = {"name": SITE}
		if method == "get_backup_link":
			self.framework.form_dict.update(backup="copy-a", file="database")

	def request_as(self, user, sid, team=None):
		base.OrganizationClosureTest.request_as(self, user, sid, team)
		if self.framework.request.path.endswith("press.api.site.backups"):
			target, _options = self.framework.local.press_request_target
			return target(name=self.framework.form_dict["name"])

	def test_other_team_session_cannot_list_or_fetch_closed_site_backups(self):
		for method in ("backups", "get_backup_link"):
			self.target(method)
			for header in (None, "team-a", "team-b"):
				with self.subTest(method=method, header=header), self.assertRaises(base.PermissionDenied):
					self.request_as(MEMBER, "sid-shared", team=header)

	def test_existing_session_and_sign_in_rules_remain_in_force(self):
		with self.assertRaises(base.PermissionDenied):
			self.closure.require_open_organization("owner-a@example.test")
		self.press.sessions["stale"] = "owner-a@example.test"
		with self.assertRaises(base.PermissionDenied):
			self.request_as("owner-a@example.test", "stale")
		self.headers["X-Frappe-CSRF-Token"] = self.framework.session.data["csrf_token"]
		with self.assertRaises(base.PermissionDenied):
			self.closure.closure_backup_deadline(SITE)

	def test_withdrawal_restores_the_ordinary_press_path(self):
		self.record["delete_on"] = None
		self.record["pending_backups"] = "{}"
		self.press.teams["team-a"]["enabled"] = 1
		self.backups = [("copy-a", "team-a", "Available")]
		self.list_copies.return_value = [{"name": "copy-a"}]
		for method in ("backups", "get_backup_link"):
			self.target(method)
			self.request_as(MEMBER, "sid-shared", team="team-a")
		self.human_identity.assert_not_called()

	def test_management_and_sync_accounts_cannot_use_customer_backup_routes_after_closure(self):
		self.framework.session.user = "Administrator"
		with self.assertRaises(base.PermissionDenied):
			self.closure.guard_request()
		self.framework.session.user = "identity-sync@example.test"
		self.framework.local.flags.press_identity_sync = True
		with self.assertRaises(base.PermissionDenied):
			self.closure.guard_request()

	def test_open_site_and_unrelated_calls_still_reach_press(self):
		self.target("all")
		self.request_as(MEMBER, "sid-shared", team="team-b")
		self.site.team = "team-b"
		self.backups = [("copy-a", "team-b", "Available")]
		for method in ("backups", "get_backup_link"):
			self.target(method)
			self.request_as(MEMBER, "sid-shared", team="team-b")
		self.human_identity.assert_not_called()

	def test_site_transfer_keeps_closed_team_backups_private(self):
		self.site.team = "team-b"
		self.backups = [("copy-a", "team-a", "Available")]
		self.list_copies.return_value = [{"name": "copy-a"}]
		self.target("backups")
		self.assertEqual(self.request_as(MEMBER, "sid-shared", team="team-b"), [])
		self.target("get_backup_link")
		with self.assertRaises(base.PermissionDenied):
			self.request_as(MEMBER, "sid-shared", team="team-b")

	def test_available_copies_outside_both_press_limits_are_not_considered(self):
		self.site.team = "team-b"
		# Press has already taken its ten newest local rows and the configured two offsite rows.
		rows = [{"name": f"local-{i}"} for i in range(10)] + [{"name": "off-1"}, {"name": "off-2"}]
		self.backups = [(row["name"], "team-b", "Available") for row in rows]
		self.backups.extend([("local-10", "team-a", "Available"), ("off-3", "team-a", "Available")])
		self.list_copies.return_value = rows
		self.target("backups")
		self.assertEqual(self.request_as(MEMBER, "sid-shared", team="team-b"), rows)
		self.list_copies.assert_called_once_with(name=SITE)

	def test_mixed_list_keeps_current_copies_in_press_order_and_checks_direct_links_separately(self):
		self.site.team = "team-b"
		current = {"name": "copy-b", "offsite": 1, "database_size": 100}
		older = {"name": "copy-c", "offsite": 0}
		self.list_copies.return_value = [current, {"name": "copy-a"}, older]
		self.backups = [
			("copy-a", "team-a", "Available"),
			("copy-c", "team-b", "Available"),
			("copy-b", "team-b", "Available"),
		]
		self.target("backups")
		self.framework.form_dict["backup"] = "copy-b"
		self.assertEqual(self.request_as(MEMBER, "sid-shared", team="team-b"), [current, older])
		self.target("get_backup_link")
		with self.assertRaises(base.PermissionDenied):
			self.request_as(MEMBER, "sid-shared", team="team-b")
		self.framework.form_dict["backup"] = "copy-b"
		self.request_as(MEMBER, "sid-shared", team="team-b")

	def test_press_permission_denial_is_preserved(self):
		self.site.team = "team-b"
		self.target("backups")
		self.list_copies.side_effect = base.PermissionDenied("Press denied access")
		with self.assertRaisesRegex(base.PermissionDenied, "Press denied access"):
			self.request_as(MEMBER, "sid-shared", team="team-b")
		self.list_copies.assert_called_once_with(name=SITE)

	def test_only_existing_press_addresses_may_invoke_the_override(self):
		self.site.team = "team-b"
		self.target("backups")
		self.assertEqual(
			self.overrides.get("press.api.site.backups"),
			"press_tr.press_identity.organization_closure.site_backups",
		)
		self.framework.request.path = "/api/method/press_tr.press_identity.organization_closure.site_backups"
		with self.assertRaises(base.PermissionDenied):
			self.closure.site_backups(name=SITE)
		self.list_copies.assert_not_called()
		for prefix in ("/api/method/", "/api/v1/method/", "/api/v2/method/"):
			self.framework.request.path = prefix + "press.api.site.backups"
			self.assertEqual(self.request_as(MEMBER, "sid-shared", team="team-b"), [])

	def test_missing_ownership_of_a_listed_copy_does_not_disclose_it(self):
		self.site.team = "team-b"
		self.target("backups")
		self.list_copies.return_value = [{"name": "orphaned"}, {"name": "removed"}]
		self.backups = [("orphaned", None, "Available")]
		self.assertEqual(self.request_as(MEMBER, "sid-shared", team="team-b"), [])
		self.target("get_backup_link")
		for name in ("orphaned", "removed"):
			self.framework.form_dict["backup"] = name
			with self.subTest(backup=name), self.assertRaises(base.PermissionDenied):
				self.request_as(MEMBER, "sid-shared", team="team-b")

	def test_unavailable_previous_copy_does_not_block_current_teams_backups(self):
		self.site.team = "team-b"
		self.backups = [("copy-a", "team-a", "Unavailable"), ("copy-b", "team-b", "Available")]
		self.target("backups")
		self.list_copies.return_value = [{"name": "copy-b"}]
		self.assertEqual(self.request_as(MEMBER, "sid-shared", team="team-b"), [{"name": "copy-b"}])
		self.target("get_backup_link")
		with self.assertRaises(base.PermissionDenied):
			self.request_as(MEMBER, "sid-shared", team="team-b")
		self.framework.form_dict["backup"] = "copy-b"
		self.request_as(MEMBER, "sid-shared", team="team-b")

	def test_owner_or_admin_gets_only_the_stored_deadline_and_no_press_link(self):
		self.framework.db.get_single_value = lambda dt, field: 90
		self.roles.is_admin_user.return_value = True
		end = self.record["withdraw_until"]
		self.press.clock_time = end - timedelta(microseconds=1)
		self.assertEqual(self.closure.closure_backup_deadline(SITE), end)
		self.roles.is_admin_user.assert_called_once_with("team-a")
		with self.assertRaises(base.PermissionDenied):
			self.closure.guard_request()
		self.roles.is_admin_user.return_value = False
		self.press.teams["team-a"]["user"] = MEMBER
		self.assertEqual(self.closure.closure_backup_deadline(SITE), end)
		with self.assertRaises(base.PermissionDenied):
			self.closure.guard_request()

	def test_expiry_is_exclusive_and_retention_never_extends_it(self):
		self.roles.is_admin_user.return_value = True
		for now in (self.record["withdraw_until"], datetime.combine(self.record["delete_on"], time.min)):
			self.press.clock_time = now
			with self.subTest(now=now), self.assertRaises(base.PermissionDenied):
				self.closure.closure_backup_deadline(SITE)

	def test_non_admin_removed_member_and_unverified_person_are_refused(self):
		with self.assertRaises(base.PermissionDenied):
			self.closure.closure_backup_deadline(SITE)
		self.roles.is_admin_user.return_value = True
		self.press.members["team-a"].remove(MEMBER)
		with self.assertRaises(base.PermissionDenied):
			self.closure.closure_backup_deadline(SITE)
		self.press.members["team-a"].append(MEMBER)
		self.headers.clear()
		with self.assertRaises(base.PermissionDenied):
			self.closure.closure_backup_deadline(SITE)
		self.headers["X-Frappe-CSRF-Token"] = self.framework.session.data["csrf_token"]
		self.human_identity.side_effect = base.PermissionDenied
		with self.assertRaises(base.PermissionDenied):
			self.closure.closure_backup_deadline(SITE)

	def test_missing_dates_invalid_snapshot_and_archived_sites_fail_closed(self):
		self.roles.is_admin_user.return_value = True
		for field, invalid_entry in (
			("withdraw_until", None),
			("closed_at", self.press.clock_time + timedelta(days=1)),
			("pending_backups", "{}"),
			("pending_backups", "invalid"),
			("pending_backups", '["a.test"]'),
		):
			original = self.record[field]
			self.record[field] = invalid_entry
			with (
				self.subTest(field=field, invalid_entry=invalid_entry),
				self.assertRaises(base.PermissionDenied),
			):
				self.closure.closure_backup_deadline(SITE)
			self.record[field] = original
		self.site.status = "Archived"
		with self.assertRaises(base.PermissionDenied):
			self.closure.closure_backup_deadline(SITE)
