# SPDX-License-Identifier: AGPL-3.0
"""CC-P761: the closure periods and the real erasure setting (CC-P760, part 1).

Two periods replace the 30 day retention setting: a 32 day withdrawal period and a 180 day backup
erasure period. Real erasure starts turned off. While it is off, the manual erasure endpoint refuses
and deletes nothing. A migration keeps old deletion dates at least six calendar months after closure.
The tests reuse the in-memory Press of CC-30 and CC-P225. All data is invented.
"""

import ast
import itertools
import json
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

import test_cc_30 as closure_base
import test_cc_p224 as archive_base
import test_cc_p225 as erasure_base

from press_tr.press_identity.test_closure_download import ClosureDownloadAccessTests
from press_tr.press_identity.test_organization_closure import ReactivationAccessTests

SETTINGS = Path(__file__).resolve().parents[1] / "press_tr/press_identity/custom/press_settings.json"
REAL_ERASURE = "custom_ptr_real_erasure_enabled"


def setting_fields() -> dict:
	return {field["fieldname"]: field for field in json.loads(SETTINGS.read_text())["custom_fields"]}


class ClosurePeriodDefaultsTest(unittest.TestCase):
	setUp = closure_base.OrganizationClosureTest.setUp
	close_event = closure_base.OrganizationClosureTest.close_event

	def test_defaults_are_32_withdrawal_days_180_backup_days_and_real_erasure_off(self):
		fields = setting_fields()
		self.assertNotIn("custom_ptr_closure_retention_days", fields)
		self.assertEqual(fields["custom_ptr_closure_withdrawal_days"]["default"], "32")
		self.assertEqual(fields["custom_ptr_backup_erasure_days"]["default"], "180")
		self.assertEqual(fields[REAL_ERASURE]["fieldtype"], "Check")
		self.assertEqual(fields[REAL_ERASURE]["default"], "0")
		# Press Settings was never saved, so the closure reads the field defaults.
		framework = self.framework
		framework.db.get_single_value = lambda doctype, field: None
		framework.get_meta = lambda doctype: SimpleNamespace(
			get_field=lambda name: SimpleNamespace(default=fields[name]["default"])
		)
		framework.enqueue = Mock()

		self.close_event("org-a")

		[record] = self.press.records.values()
		self.assertEqual(record["delete_on"], self.press.clock_time.date() + timedelta(days=32 + 180))
		# CC-P762: the sites stay in place in the withdrawal period and are archived after it.
		self.assertIn("stay in place", fields["custom_ptr_closure_withdrawal_days"]["description"])
		self.assertIn("After it", fields["custom_ptr_closure_withdrawal_days"]["description"])
		framework.enqueue.assert_not_called()
		self.assertNotIn("dry run", fields[REAL_ERASURE]["description"])
		for condition in ("withdraw", "download", "email", "contract"):
			self.assertIn(condition, fields[REAL_ERASURE]["description"])

	def test_short_periods_never_set_a_date_before_six_calendar_months(self):
		periods = {"custom_ptr_closure_withdrawal_days": 10, "custom_ptr_backup_erasure_days": 30}
		self.framework.db.get_single_value = lambda doctype, field: periods[field]
		self.framework.enqueue = Mock()

		self.close_event("org-a")

		[record] = self.press.records.values()
		self.assertEqual(record["delete_on"], date(2027, 6, 25))

	def test_broken_period_still_closes_access_and_sends_no_end(self):
		self.framework.log_error = Mock()
		for broken in (0, "0", -3, "on"):
			with self.subTest(broken=broken):
				self.press.records.clear()
				self.press.teams["team-a"]["enabled"] = 1
				self.framework.db.get_single_value = lambda doctype, field, broken=broken: broken
				answer = self.close_event("org-a")
				self.assertEqual(self.press.teams["team-a"]["enabled"], 0)
				self.assertIsNone(answer["withdraw_until"])
				[record] = self.press.records.values()
				# The contract floor keeps the backups six calendar months after closure.
				self.assertEqual(record["delete_on"], date(2027, 6, 25))
		self.framework.log_error.assert_called()


class RealErasureSettingTest(unittest.TestCase):
	today = erasure_base.TenantErasureTest.today
	start = erasure_base.TenantErasureTest.start
	erase = erasure_base.TenantErasureTest.erase

	def test_b4_manual_erasure_is_refused_while_real_erasure_is_off(self):
		self.start(delete_on=date(2026, 12, 1))
		self.settings = {REAL_ERASURE: int(setting_fields()[REAL_ERASURE]["default"])}

		with self.assertRaises(erasure_base.Refused):
			self.erase()

		self.assertEqual(self.press.deleted_objects, [])
		self.assertEqual(self.press.snapshots_dropped, [])
		self.assertEqual(self.press.cleaned_servers, [])
		self.assertEqual(
			{row["files_availability"] for row in self.press.tables["Site Backup"]}, {"Available"}
		)
		self.assertEqual(len(self.press.tables["Site Config"]), 18)
		self.assertEqual(len(self.keycloak.clients), 6)
		self.assertEqual(self.keycloak.requests, [])
		self.assertEqual(self.press.tables["PTR Tenant Erasure"], [])
		self.assertEqual(self.press.checked_teams, [])

	def test_erasure_run_refuses_while_real_erasure_is_off(self):
		self.start(delete_on=date(2026, 12, 1))
		self.settings = {}

		with self.assertRaises(erasure_base.Refused):
			self.erasure.TenantErasure(*[None] * 6, clock=lambda: self.today, user="op").run("closure-a")
		with self.assertRaises(erasure_base.Refused):
			self.erasure.tenant_erasure().run("closure-a")

		self.assertEqual(self.press.deleted_objects, [])
		self.assertEqual(self.keycloak.requests, [])
		self.assertEqual(self.press.tables["PTR Tenant Erasure"], [])

	def test_real_erasure_cannot_be_turned_on_before_its_three_parts_work(self):
		self.start(delete_on=None)
		ready = []
		self.erasure.ready_parts = lambda: list(ready)
		validate = self.erasure.validate_real_erasure_setting

		validate(SimpleNamespace(get={REAL_ERASURE: 0}.get))
		for parts in ([], ["withdrawal", "download"], ["withdrawal", "final_email"]):
			ready[:] = parts
			with self.assertRaises(erasure_base.Invalid):
				validate(SimpleNamespace(get={REAL_ERASURE: 1}.get))
		ready[:] = ["withdrawal", "download", "final_email"]
		validate(SimpleNamespace(get={REAL_ERASURE: 1}.get))

	def test_old_closure_deletion_date_is_not_earlier_than_six_calendar_months(self):
		self.start(delete_on=None)
		closures = self.press.tables["PTR Organization Closure"]
		closures[:] = [
			# Closed under the old 30 day setting. Moves to six calendar months after closure.
			{"name": "old-short", "closed_at": datetime(2026, 8, 31, 15, 0), "delete_on": date(2026, 9, 30)},
			# A later date stays as it is.
			{"name": "old-later", "closed_at": datetime(2026, 11, 2, 8, 0), "delete_on": date(2027, 7, 1)},
			{"name": "no-date", "closed_at": datetime(2026, 12, 20, 8, 0), "delete_on": None},
		]
		removed, singles, notes = [], {}, []
		self.framework.delete_doc_if_exists = lambda doctype, name: removed.append((doctype, name))
		self.framework.db.get_singles_dict = lambda doctype: dict(singles)
		self.framework.db.set_single_value = lambda doctype, field, days: singles.update({field: days})
		self.framework.get_doc = lambda values: SimpleNamespace(insert=lambda **kw: notes.append(values))
		erasure_base.load(
			"press_tr.press_identity.closure_periods",
			erasure_base.APP / "press_identity" / "closure_periods.py",
		)
		migration = erasure_base.load(
			"press_tr.patches.keep_closure_deletion_after_contract_floor",
			erasure_base.APP / "patches" / "keep_closure_deletion_after_contract_floor.py",
		)

		migration.execute()
		migration.execute()

		self.assertEqual(
			{row["name"]: row["delete_on"] for row in closures},
			{"old-short": date(2027, 2, 28), "old-later": date(2027, 7, 1), "no-date": date(2027, 6, 20)},
		)
		self.assertEqual(removed, [("Custom Field", "Press Settings-custom_ptr_closure_retention_days")] * 2)
		self.assertEqual(notes, [])

		# An old retention longer than 32 + 180 days is kept, and the change is written down.
		singles.update({"custom_ptr_closure_retention_days": "300"})
		migration.execute()
		self.assertEqual(singles["custom_ptr_backup_erasure_days"], 300 - 32)
		[note] = notes
		self.assertEqual((note["doctype"], note["reference_doctype"]), ("Comment", "Press Settings"))
		self.assertIn("300", note["content"])


class WithdrawalPeriodArchiveTest(unittest.TestCase):
	"""CC-P762: closure stops access only. The sites stay until the withdrawal period ends."""

	setUp = archive_base.ClosureArchiveTest.setUp
	close_event = archive_base.ClosureArchiveTest.close_event
	start = archive_base.ClosureArchiveTest.start
	due_closures = archive_base.ClosureArchiveTest.due_closures
	drain = archive_base.ClosureArchiveTest.drain

	def assert_sites_untouched(self):
		for site in self.sites.values():
			site.backup.assert_not_called()
			site.archive.assert_not_called()
			self.assertEqual(site.status, "Active")

	def test_b_nothing_is_backed_up_archived_or_deleted_before_day_32_ends(self):
		self.start(wait=31)
		self.drain()
		self.assertEqual(self.closure.start_due_archives(), [])
		# Even a queued start job refuses inside the period.
		self.closure.process_site(team="team-a", site="a.test", start=True)
		self.assert_sites_untouched()
		self.assertEqual(json.loads(self.record["pending_backups"]), {"a.test": None, "b.test": None})
		self.assertEqual(self.press.teams["team-a"]["enabled"], 0)
		self.assertGreater(self.record["delete_on"], self.press.clock_time.date())

	def test_b1_withdrawal_on_day_10_finds_the_site_not_archived(self):
		self.start(wait=10)
		self.drain()
		# The customer withdraws and the team opens again. Later runs leave its sites alone.
		self.press.teams["team-a"]["enabled"] = 1
		self.press.clock_time += timedelta(days=30)
		self.closure.start_due_archives()
		self.drain()
		self.assert_sites_untouched()

	def test_old_closure_backup_waits_for_the_period_and_is_archived_after_it(self):
		# A closure before CC-P762 already started the backup of a.test.
		self.start(wait=0)
		self.record["pending_backups"] = json.dumps({"a.test": "a.test-copy", "b.test": None})
		self.press.clock_time += timedelta(days=10)
		archive_base.ClosureArchiveTest.complete(self, "a.test")
		self.sites["a.test"].archive.assert_not_called()
		self.press.clock_time += timedelta(days=23)
		self.assertEqual(sorted(self.closure.start_due_archives()), ["a.test", "b.test"])
		self.drain()
		self.sites["a.test"].archive.assert_called_once()
		self.sites["b.test"].backup.assert_called_once()

	def test_press_and_manual_archive_jobs_skip_a_closing_site(self):
		self.start(wait=10)
		job = SimpleNamespace(job_type="Archive Site", site="a.test")
		with self.assertRaises(self.framework.PermissionError):
			self.closure.guard_archive_job(job)
		# Other jobs and other teams' sites are not touched.
		self.closure.guard_archive_job(SimpleNamespace(job_type="Backup Site", site="a.test"))
		self.closure.guard_archive_job(SimpleNamespace(job_type="Archive Site", site="other.test"))
		# The closure itself archives after the period and a verified offsite backup.
		self.press.clock_time += timedelta(days=23)
		self.sites["a.test"].archive.side_effect = lambda **kw: self.closure.guard_archive_job(job)
		self.closure.start_due_archives()
		self.drain()
		archive_base.ClosureArchiveTest.complete(self, "a.test")
		self.sites["a.test"].archive.assert_called_once()
		self.assertNotIn(self.closure.CLOSURE_ARCHIVE_FLAG, self.framework.flags)
		# After a withdrawal the team is open, so a later archive is Press's own decision.
		self.press.teams["team-a"]["enabled"] = 1
		self.closure.guard_archive_job(SimpleNamespace(job_type="Archive Site", site="b.test"))

	def test_press_sends_the_single_end_of_the_withdrawal_period(self):
		self.start(wait=3)
		repeated = self.close_event("org-a")
		self.assertTrue(repeated["repeated"])
		closed_at = self.record["closed_at"]
		# Press keeps its system time. The site gets the end in UTC: Istanbul is UTC+3.
		end = closed_at + timedelta(days=32, hours=-3)
		self.assertEqual(repeated["withdraw_until"], end.isoformat() + "+00:00")
		for wrong in ("on", -1, "-5", 0, "0"):
			with self.subTest(wrong=wrong), self.assertRaises(Exception) as refused:
				self.framework.db.get_single_value = lambda dt, field, wrong=wrong: wrong
				self.closure.start_due_archives()
			self.assertIn("positive", str(refused.exception))
		self.assert_sites_untouched()

	def test_b_failed_or_incomplete_backup_keeps_the_site_waiting_and_guarded(self):
		self.start(wait=33)
		self.drain()
		backup = self.backups["a.test-copy"]
		backup.status = "Failure"
		self.closure.on_backup_update(backup)
		self.drain()
		self.backups["b.test-copy"].offsite = 0
		archive_base.ClosureArchiveTest.complete(self, "b.test")
		for name in ("a.test", "b.test"):
			self.sites[name].archive.assert_not_called()
			with self.assertRaises(self.framework.PermissionError):
				self.closure.guard_archive_job(SimpleNamespace(job_type="Archive Site", site=name))
		self.assertEqual(json.loads(self.record["pending_backups"]), {"a.test": None, "b.test": None})
		# The next run takes a new offsite backup, and only a verified one archives the site.
		self.assertEqual(sorted(self.closure.start_due_archives()), ["a.test", "b.test"])
		self.drain()
		self.assertEqual(self.sites["a.test"].backup.call_count, 2)
		backup.status = "Pending"
		archive_base.ClosureArchiveTest.complete(self, "a.test")
		self.sites["a.test"].archive.assert_called_once()

	def test_press_archive_job_leaves_closing_sites_out_before_it_selects(self):
		self.start(wait=10)
		conditions = []
		site_table = SimpleNamespace(
			_table_name="tabSite", name=SimpleNamespace(notin=lambda names: ("not in", sorted(names)))
		)

		class Query:
			def where(self, condition):
				conditions.append(condition)
				return self

		def from_(table):
			return Query()

		self.framework.qb = SimpleNamespace(from_=from_)
		press_site = ModuleType("press.press.doctype.site.site")
		# Press v0.154.1 selects 15 suspended sites with one Site query per run.
		press_site.archive_suspended_sites = lambda: self.framework.qb.from_(site_table).where("suspended")
		get_all = self.framework.get_all
		self.framework.get_all = lambda dt, **kw: (
			[
				SimpleNamespace(team=r["team"], pending_backups=r["pending_backups"])
				for r in self.press.records.values()
			]
			if dt == "PTR Organization Closure" and "team" not in kw.get("filters", {})
			else get_all(dt, **kw)
		)
		job = "press.press.doctype.site.site.archive_suspended_sites"
		with patch.dict(sys.modules, {press_site.__name__: press_site}):
			self.closure.before_job(kwargs={"job_type": job})
			self.closure.before_job(kwargs={"job_type": job})
			sys.modules[press_site.__name__].archive_suspended_sites()
		self.assertEqual(conditions, [("not in", ["a.test", "b.test"]), "suspended"])
		self.assertIs(self.framework.qb.from_, from_)
		# After a withdrawal the team is open, so Press selects its sites again.
		self.press.teams["team-a"]["enabled"] = 1
		self.assertEqual(self.closure.closing_sites(), [])

	def test_site_migration_archives_its_old_copy_of_a_closing_site(self):
		self.start(wait=10)
		migrations = {("a.test", "bench-old")}
		targets = set()
		registered = {"a.test": "bench-old"}
		self.framework.db.exists = lambda dt, filters: (
			dt == "Site Migration"
			and filters["status"] == ["in", ["Pending", "Running"]]
			and (
				(filters["site"], filters.get("source_bench")) in migrations
				or (filters["site"], filters.get("destination_bench")) in targets
			)
		)
		get_value = self.framework.db.get_value
		self.framework.db.get_value = lambda dt, key, *args, **kw: (
			registered[key] if dt == "Site" and args[:1] == ("bench",) else get_value(dt, key, *args, **kw)
		)

		def archive(bench):
			self.closure.guard_archive_job(
				SimpleNamespace(job_type="Archive Site", site="a.test", bench=bench)
			)

		archive("bench-old")
		for bench in ("bench-new", None):
			with self.subTest(bench=bench), self.assertRaises(self.framework.PermissionError):
				archive(bench)
		# A failed migration removes its half copy on the destination (site_migration.py:449-462).
		targets.add(("a.test", "bench-new"))
		archive("bench-new")
		# The site's own copy is never archived, also when Press already moved the site there.
		registered["a.test"] = "bench-new"
		migrations.clear()
		with self.assertRaises(self.framework.PermissionError):
			archive("bench-new")

	def suspend_for_closure(self, suspensions=None):
		"""Press's daily audit suspends the sites of a disabled team (press/audit.py:636)."""
		activity = {}
		for site in self.sites.values():
			site.unsuspend = Mock(side_effect=lambda reason, site=site: setattr(site, "status", "Active"))
		for name, reason, when in suspensions or (
			("a.test", "Disabled Team", self.press.clock_time),
			("b.test", "Unpaid Invoices", self.press.clock_time),
		):
			self.sites[name].status, self.sites[name].suspended_at = "Suspended", when
			activity[name] = [SimpleNamespace(reason=reason, creation=when)]
		get_all, set_value = self.framework.get_all, self.framework.db.set_value

		def press_set_value(dt, name, field, new_value=None, update_modified=True):
			if dt != "Site":
				return set_value(dt, name, field, new_value)
			self.assertFalse(update_modified)
			setattr(self.sites[name], field, new_value)

		self.framework.db.set_value = press_set_value

		def press_get_all(dt, **kw):
			filters = kw.get("filters", {})
			if dt == "Site Activity":
				self.assertEqual(
					(filters["action"], kw["order_by"], kw["limit"]), ("Suspend Site", "creation desc", 1)
				)
				return activity.get(filters["site"], [])
			return get_all(dt, **kw)

		self.framework.get_all = press_get_all

	def enable_team(self):
		self.press.teams["team-a"]["enabled"] = 1
		team = SimpleNamespace(name="team-a", enabled=1, has_value_changed=lambda field: field == "enabled")
		self.closure.on_team_update(team)

	def test_withdrawal_on_day_30_opens_the_sites_that_the_closure_suspended(self):
		self.start(wait=30)
		self.suspend_for_closure()
		# The Team form: an authorized person ticks Enabled.
		self.enable_team()
		self.sites["a.test"].unsuspend.assert_called_once()
		self.assertEqual(self.sites["a.test"].status, "Active")
		# b.test waits for an unpaid invoice. The withdrawal does not open it.
		self.sites["b.test"].unsuspend.assert_not_called()
		self.assertEqual(self.sites["b.test"].status, "Suspended")
		self.assertIsNone(self.record["delete_on"])

	def test_withdrawal_through_press_enable_account_keeps_its_unsuspend(self):
		self.start(wait=30)
		self.suspend_for_closure()
		# Press's enable_account unsuspends the team's sites, then saves the Team.
		self.sites["a.test"].status = "Active"
		self.enable_team()
		self.sites["a.test"].unsuspend.assert_not_called()
		self.assertIsNone(self.record["delete_on"])
		self.assertEqual(json.loads(self.record["pending_backups"]), {})

	def test_failed_unsuspend_keeps_the_closure_and_its_guard(self):
		self.start(wait=30)
		self.suspend_for_closure()
		self.sites["a.test"].unsuspend.side_effect = RuntimeError("proxy offline")
		with self.assertRaises(RuntimeError):
			self.enable_team()
		# The error rolls the Team save back. The closure record keeps its sites and date.
		self.assertIsNotNone(self.record["delete_on"])
		self.assertEqual(json.loads(self.record["pending_backups"]), {"a.test": None, "b.test": None})

	def test_withdrawal_clears_the_closure_so_a_later_closure_starts_again(self):
		self.start(wait=10)
		team = SimpleNamespace(name="team-a", enabled=1, has_value_changed=lambda field: field == "enabled")
		self.press.teams["team-a"]["enabled"] = 1
		self.closure.on_team_update(team)
		self.assertEqual(json.loads(self.record["pending_backups"]), {})
		self.assertIsNone(self.record["delete_on"])
		# Press disables the team for another reason. The old closure date archives nothing.
		self.press.teams["team-a"]["enabled"] = 0
		self.press.clock_time += timedelta(days=30)
		self.closure.start_due_archives()
		self.drain()
		self.assert_sites_untouched()
		self.closure.guard_archive_job(SimpleNamespace(job_type="Archive Site", site="a.test"))
		# A new closure counts from its own day, not from the withdrawn one.
		again = self.close_event("org-a")
		self.assertFalse(again["repeated"])
		self.assertEqual(self.record["closed_at"], self.press.clock_time)
		self.assertEqual(json.loads(self.record["pending_backups"]), {"a.test": None, "b.test": None})


# The reason and its age at closure of a.test and b.test: open, unpaid invoice, account disabled.
BEFORE_CLOSURE = {
	"open": ("Disabled Team", 0),
	"invoice": ("Unpaid Invoices", 10),
	"account": ("Account disabled", 5),
}


class WithdrawalTableTest(ReactivationAccessTests, unittest.TestCase):
	"""CC-P762: each state before closure, each day and each Press withdrawal path."""

	setUp = archive_base.ClosureArchiveTest.setUp
	close_event = archive_base.ClosureArchiveTest.close_event
	start = archive_base.ClosureArchiveTest.start
	due_closures = archive_base.ClosureArchiveTest.due_closures
	suspend_for_closure = WithdrawalPeriodArchiveTest.suspend_for_closure
	enable_team = WithdrawalPeriodArchiveTest.enable_team

	def press_archive_selection(self):
		"""Press v0.154.1 archives sites suspended at least 21 days, leaving closing sites out."""
		cutoff = self.press.clock_time - timedelta(days=21)
		closing = set().union(
			*(
				self.closure.waiting_sites(r["team"], r["pending_backups"])
				for r in self.press.records.values()
			)
		)
		return [
			s.name
			for s in self.sites.values()
			if s.status == "Suspended" and s.suspended_at <= cutoff and s.name not in closing
		]

	def reactivate_account(self, *, accounts=("team-a",), actor=None, **changes):
		# Press v0.154.1 account.py:455 and team.py:421,1617. Press unsuspends every
		# suspended site before Team.save(), including sites with unpaid invoices.
		def press_enable():
			for site in self.sites.values():
				if site.team == "team-a" and site.status == "Suspended":
					site.unsuspend("Account enabled")
			self.enable_team()

		class Session(dict):
			user = property(lambda row: row["user"], lambda row, user: row.update(user=user))

		owner = self.press.teams["team-a"]["user"]
		self.framework.session = Session(user=actor or owner, sid="owner-session")
		self.framework.form_dict = {}
		team = SimpleNamespace(
			name="team-a",
			user=owner,
			enabled=0,
			parent_team=None,
			enable_account=Mock(side_effect=press_enable),
			save=Mock(side_effect=self.enable_team),
			add_comment=Mock(),
		)
		vars(team).update(changes)
		get_doc = self.framework.get_doc

		def get_locked_team(doctype, name, **kwargs):
			if doctype == "Team":
				self.assertEqual((name, kwargs["for_update"]), (team.name, True))
				return team
			return get_doc(doctype, name, **kwargs)

		def owned_accounts(doctype, filters, fieldname, *, for_update, pluck, limit):
			self.assertEqual((doctype, fieldname, for_update, pluck, limit), ("Team", "name", True, True, 2))
			self.assertEqual(filters, {"user": owner, "parent_team": ("is", "not set")})
			return list(accounts)

		self.framework.db.get_values = Mock(side_effect=owned_accounts)
		hooks = ast.parse((closure_base.APP / "hooks.py").read_text(encoding="utf-8"))
		overrides = next(
			ast.literal_eval(node.value)
			for node in hooks.body
			if isinstance(node, ast.Assign) and node.targets[0].id == "override_whitelisted_methods"
		)
		reactivation_method = overrides.get("press.api.account.reactivate_account")
		self.assertEqual(
			reactivation_method, "press_tr.press_identity.organization_closure.reactivate_account"
		)
		with patch.object(self.framework, "get_doc", get_locked_team):
			try:
				self.assertEqual(self.closure.reactivate_account(), "team-a")
			finally:
				self.assertEqual(self.framework.session.user, actor or owner)
		return team

	def withdraw(self, path):
		sites = {
			name: (site.status, site.suspended_at)
			for name, site in self.sites.items()
			if name != "other.test"
		}
		try:
			if path == "reactivate_account":
				self.reactivate_account()
			else:
				self.enable_team()
		except self.framework.PermissionError:
			# The refused save rolls back the request.
			self.press.teams["team-a"]["enabled"] = 0
			for name, (status, suspended_at) in sites.items():
				self.sites[name].status, self.sites[name].suspended_at = status, suspended_at
			raise

	def test_withdrawal_table(self):
		for before, day, path in itertools.product(
			BEFORE_CLOSURE, (0, 21, 32, 33, 40), ("Enabled", "reactivate_account")
		):
			with self.subTest(before=before, day=day, path=path):
				self.setUp()
				self.start(wait=0)
				closed_at = self.record["closed_at"]
				self.reason, age = BEFORE_CLOSURE[before]
				self.suspend_for_closure(
					[(name, self.reason, closed_at - timedelta(days=age)) for name in ("a.test", "b.test")]
				)
				# Day N runs from N - 1 to N days after closure.
				self.press.clock_time = closed_at + timedelta(days=max(day - 1, 0), hours=12 if day else 0)
				now, kept = self.press.clock_time, dict(self.record)
				if day > 32:
					with self.assertRaises(self.framework.PermissionError):
						self.withdraw(path)
					self.assertEqual(self.record, kept)
					for site in self.sites.values():
						site.unsuspend.assert_not_called()
					self.assertEqual(self.press.teams["team-a"]["enabled"], 0)
					self.assertEqual(
						{s.status for s in self.sites.values() if s.team == "team-a"}, {"Suspended"}
					)
				else:
					self.withdraw(path)
					self.assertIsNone(self.record["delete_on"])
					for name in ("a.test", "b.test"):
						site = self.sites[name]
						self.assertEqual(site.status, "Suspended" if before == "invoice" else "Active")
						if before == "invoice":
							# Press waits 21 days again from the withdrawal before it archives.
							self.assertEqual(site.suspended_at, now)
				self.assertEqual(self.press_archive_selection(), [])
				self.press.clock_time = now + timedelta(days=20)
				self.assertEqual(self.press_archive_selection(), [])
				for site in self.sites.values():
					site.archive.assert_not_called()

	def test_reactivation_checks_the_locked_account_before_changing_any_sites(self):
		self.start(wait=3)
		self.suspend_for_closure()
		for changes in ({"enabled": 1}, {"parent_team": "team-b"}):
			with self.subTest(changes=changes), self.assertRaises(self.framework.PermissionError):
				self.reactivate_account(**changes)
		self.assertEqual(self.press.teams["team-a"]["enabled"], 0)
		self.assertIsNotNone(self.record["delete_on"])
		for site in self.sites.values():
			site.unsuspend.assert_not_called()

	def test_reactivation_rejects_ambiguous_accounts_even_on_retry(self):
		self.start(wait=3)
		self.suspend_for_closure()
		for accounts in ((), ("team-a", "team-b"), ("team-b", "team-a")):
			with self.subTest(accounts=accounts), self.assertRaises(self.framework.PermissionError):
				self.reactivate_account(accounts=accounts)
		self.assertEqual(self.press.teams["team-a"]["enabled"], 0)
		self.assertIsNotNone(self.record["delete_on"])
		for site in self.sites.values():
			site.unsuspend.assert_not_called()

	def test_reactivation_respects_a_press_save_rejection_and_restores_the_owner(self):
		self.start(wait=3)
		self.suspend_for_closure()
		rejected = Mock(side_effect=self.framework.PermissionError)
		with self.assertRaises(self.framework.PermissionError):
			self.reactivate_account(save=rejected)
		rejected.assert_called_once_with()
		self.assertEqual(self.press.teams["team-a"]["enabled"], 0)
		self.assertIsNotNone(self.record["delete_on"])
		for site in self.sites.values():
			site.unsuspend.assert_not_called()

	def test_reactivation_without_a_closure_keeps_the_press_account_flow(self):
		self.start(wait=3)
		self.suspend_for_closure()
		self.press.records.clear()
		team = self.reactivate_account()
		team.enable_account.assert_called_once_with()

	def test_reactivation_of_a_closed_team_selects_only_its_closure_suspensions(self):
		self.start(wait=30)
		self.suspend_for_closure()
		team = self.reactivate_account()
		team.enable_account.assert_not_called()
		self.sites["a.test"].unsuspend.assert_called_once_with(self.closure.WITHDRAWAL_REASON)
		self.sites["b.test"].unsuspend.assert_not_called()
		self.assertEqual(self.sites["b.test"].suspended_at, self.press.clock_time)
		self.press.clock_time += timedelta(days=21)
		self.assertEqual(self.press_archive_selection(), ["b.test"])

	def test_withdrawal_on_day_32_opens_and_on_day_33_is_refused(self):
		for wait, refused in ((31, False), (32, True)):
			with self.subTest(wait=wait):
				self.setUp()
				self.start(wait=wait)
				delete_on = self.record["delete_on"]
				if refused:
					with self.assertRaises(self.framework.PermissionError):
						self.enable_team()
					# The legal hold and the deletion date stay.
					self.assertEqual((self.record["delete_on"], self.record["legal_hold"]), (delete_on, 0))
				else:
					self.enable_team()
					self.assertIsNone(self.record["delete_on"])

	def test_withdrawal_with_a_broken_period_is_refused(self):
		self.start(wait=3)
		self.framework.db.get_single_value = lambda doctype, field: "on"
		with self.assertRaises(self.framework.PermissionError):
			self.enable_team()
		self.assertIsNotNone(self.record["delete_on"])


if __name__ == "__main__":
	unittest.main()


class ArchiveDeletionDateTest(unittest.TestCase):
	"""CC-P763: the backups are deleted the backup erasure period after the archive ends."""

	setUp = archive_base.ClosureArchiveTest.setUp
	close_event = archive_base.ClosureArchiveTest.close_event
	start = archive_base.ClosureArchiveTest.start
	due_closures = archive_base.ClosureArchiveTest.due_closures
	drain = archive_base.ClosureArchiveTest.drain
	complete = archive_base.ClosureArchiveTest.complete

	def archive_both(self, *, first_day: int, last_day: int):
		self.drain()
		self.press.clock_time += timedelta(days=first_day)
		self.complete("a.test")
		self.press.clock_time += timedelta(days=last_day - first_day)
		self.complete("b.test")
		return self.press.clock_time.date()

	def test_delete_on_is_the_archive_end_day_plus_the_backup_erasure_setting(self):
		for days in (180, 200):
			with self.subTest(days=days):
				self.press.records.clear()
				self.press.teams["team-a"]["enabled"] = 1
				self.start(days=days, wait=33)
				# One archived site does not end the archive: the date waits for the last one.
				self.drain()
				self.press.clock_time += timedelta(days=2)
				self.complete("a.test")
				self.assertEqual(self.record["delete_on"], self.closed_on + timedelta(days=32 + days))
				self.press.clock_time += timedelta(days=5)
				self.complete("b.test")
				archived_on = self.press.clock_time.date()
				self.assertEqual(json.loads(self.record["pending_backups"]), {})
				self.assertEqual(self.record["delete_on"], archived_on + timedelta(days=days))
				# A repeated completion event keeps the date.
				self.press.clock_time += timedelta(days=9)
				self.complete("b.test")
				self.assertEqual(self.record["delete_on"], archived_on + timedelta(days=days))

	def test_archive_end_never_moves_an_old_date_earlier(self):
		self.start(wait=33)
		later = date(2028, 3, 1)
		self.record["delete_on"] = later
		self.archive_both(first_day=1, last_day=2)
		self.assertEqual(self.record["delete_on"], later)

	def test_short_backup_period_keeps_six_calendar_months_after_closure(self):
		self.start(days=20, wait=33)
		self.archive_both(first_day=1, last_day=1)
		self.assertEqual(self.record["delete_on"], date(2027, 6, 25))

	def test_broken_backup_period_keeps_the_date_and_logs_the_error(self):
		self.start(wait=33)
		before = self.record["delete_on"]
		periods = {"custom_ptr_closure_withdrawal_days": 32, "custom_ptr_backup_erasure_days": 0}
		self.framework.db.get_single_value = lambda dt, field: periods[field]
		self.archive_both(first_day=1, last_day=1)
		self.sites["b.test"].archive.assert_called_once()
		self.assertEqual(json.loads(self.record["pending_backups"]), {})
		self.assertEqual(self.record["delete_on"], before)
		self.framework.log_error.assert_called()


class ClosureDownloadTest(ClosureDownloadAccessTests, unittest.TestCase):
	"""CC-P764: in the withdrawal period only the owner of the closed company gets its site backup."""

	setUp = closure_base.OrganizationClosureTest.setUp
	close_event = closure_base.OrganizationClosureTest.close_event
	request_as = closure_base.OrganizationClosureTest.request_as
	sign_in = closure_base.OrganizationClosureTest.sign_in
	DOWNLOAD = "/api/method/press_tr.press_identity.closure_download.get_backup_links"

	def start(self, *organizations):
		self.download = sys.modules["press_tr.press_identity.closure_download"]
		self.framework.session.data = {"csrf_token": "trial-session"}
		self.framework.request.method = "POST"
		self.framework.local.response_headers = {}
		self.framework.form_dict = {"site": "site-a"}
		deletion = ModuleType("press_tr.press_identity.deletion")
		deletion.human_identity = lambda: self.framework.session.user
		sys.modules[deletion.__name__] = deletion
		closure_base.load("press_tr.press_identity.customer", closure_base.APP / "press_identity" / "customer.py")
		self.sites = {"site-a": "team-a", "site-b": "team-b"}
		self.activities, self.links = [], []
		press_value, press_doc = self.framework.db.get_value, self.framework.get_doc
		def get_value(doctype, name, fields=None, **options):
			if doctype == "Site":
				return self.sites.get(name)
			if doctype == "Team" and fields == ["user", "enabled"]:
				team = self.press.teams.get(name)
				return SimpleNamespace(**team) if team else None
			return press_value(doctype, name, fields, **options)

		self.framework.db.get_value = get_value
		press_all = self.framework.get_all
		self.framework.get_all = lambda dt, filters=None, **kw: (
			self.backups(filters, **kw) if dt == "Site Backup" else press_all(dt, filters, **kw)
		)

		def get_doc(doctype, name=None, **kwargs):
			if doctype == closure_base.CLOSURE_DOCTYPE:
				comment = lambda kind, text: self.activities.append((name, kind, text))
				return SimpleNamespace(add_comment=comment)
			if doctype == "Remote File":
				link = lambda log_activity=True: self.links.append((name, log_activity)) or f"https://s3.test/{name}"
				return SimpleNamespace(make_download_link=link)
			return press_doc(doctype, name, **kwargs)

		self.framework.get_doc = get_doc
		self.framework.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
		for organization in organizations:
			self.close_event(organization)

	def backups(self, filters, fields, **kwargs):
		self.assertEqual(
			{key: filters[key] for key in ("status", "offsite", "with_files", "files_availability")},
			{"status": "Success", "offsite": 1, "with_files": 1, "files_availability": "Available"},
		)
		site = filters["site"]
		row = {f"remote_{file}_file": f"{site}-{file}" for file in ("database", "private", "public")}
		return [SimpleNamespace(name=f"backup-{site}", **row)]

	def get_links_as(self, user, sid, site):
		self.framework.request.path = self.DOWNLOAD
		self.request_as(user, sid)
		self.headers["X-Frappe-CSRF-Token"] = self.framework.session.data["csrf_token"]
		self.framework.form_dict = {"site": site}
		return self.download.get_backup_links(site)

	def test_missing_or_wrong_csrf_and_extra_parameters_never_issue_links(self):
		self.start("org-a")
		self.sign_in("owner-a@example.test")
		self.framework.request.path = self.DOWNLOAD
		self.request_as("owner-a@example.test", "sid-new-owner-a@example.test")
		for token, extra in (("", {}), ("other", {}), ("trial-session", {"other": "value"})):
			self.headers["X-Frappe-CSRF-Token"] = token
			self.framework.form_dict = {"site": "site-a", **extra}
			with self.assertRaises(closure_base.PermissionDenied):
				self.download.get_backup_links("site-a")
		self.assertEqual((self.activities, self.links), ([], []))

	def test_signed_in_owner_can_start_a_download_without_access_to_other_pages(self):
		self.start("org-a")
		self.sign_in("owner-a@example.test")
		self.framework.request.path = self.DOWNLOAD
		self.request_as("owner-a@example.test", "sid-new-owner-a@example.test")
		self.framework.request.method = "GET"
		self.framework.session.data = {}
		sessions = ModuleType("frappe.sessions")
		sessions.get_csrf_token = lambda: self.framework.session.data.setdefault("csrf_token", "new-token")
		with patch.dict(sys.modules, {"frappe.sessions": sessions}):
			with self.assertRaises(closure_base.PermissionDenied):
				self.download.get_backup_links("site-b")
			reply = self.download.get_backup_links("site-a")
		self.assertEqual(reply, {"csrf_token": "new-token"})
		self.assertIn("no-store", self.framework.local.response_headers["Cache-Control"])
		self.assertEqual((self.activities, self.links), ([], []))
		self.framework.request.method = "POST"
		self.headers["X-Frappe-CSRF-Token"] = reply["csrf_token"]
		self.assertEqual(self.download.get_backup_links("site-a")["backup"], "backup-site-a")

	def test_newest_incomplete_backup_does_not_hide_older_complete_backup(self):
		self.start("org-a")
		complete = SimpleNamespace(name="full", remote_database_file="db", remote_private_file="a", remote_public_file="b")
		partial = SimpleNamespace(name="new", remote_database_file="db", remote_private_file="", remote_public_file="c")
		rows = [partial, complete]

		def select_rows(doctype, filters, limit, order_by, **kwargs):
			self.assertEqual(order_by, "creation desc")
			required = {key for key, test in filters.items() if test == ["is", "set"]}
			return [row for row in rows if all(getattr(row, key) for key in required)][:limit]

		with patch.object(self.framework, "get_all", side_effect=select_rows):
			self.assertIs(self.download.backup_to_download("site-a"), complete)
			rows.pop()
			self.assertIsNone(self.download.backup_to_download("site-a"))

	def test_b6_owner_downloads_the_backup_on_day_10_and_a_list_request_is_refused(self):
		self.start("org-a")
		self.press.clock_time += timedelta(days=10)
		self.sign_in("owner-a@example.test")
		sid = "sid-new-owner-a@example.test"

		answer = self.get_links_as("owner-a@example.test", sid, "site-a")

		self.assertEqual(answer["backup"], "backup-site-a")
		self.assertEqual(
			answer["files"],
			{file: f"https://s3.test/site-a-{file}" for file in ("database", "private", "public")},
		)
		# The customer edge sends the same method by its neutral name.
		self.framework.request.path = "/api/method/account.closure_backup"
		self.request_as("owner-a@example.test", sid)
		# One request record on the closure. Press's own link log is not repeated per file.
		self.assertEqual(len(self.activities), 1)
		self.assertEqual(self.activities, [("closure-1", "Info", "Backup download: site-a (backup-site-a)")])
		self.assertEqual({logged for name, logged in self.links}, {False})
		# The same session cannot open a record list or another Press request.
		for path in ("/api/method/frappe.client.get_list", "/api/method/press.api.site.all"):
			self.framework.request.path = path
			with self.subTest(path=path), self.assertRaises(closure_base.PermissionDenied):
				self.request_as("owner-a@example.test", sid)
		# Another person of the company gets no session and no backup.
		with self.assertRaises(closure_base.PermissionDenied):
			self.sign_in("member-a@example.test")
		self.press.sessions["sid-member"] = "member-a@example.test"
		with self.assertRaises(closure_base.PermissionDenied):
			self.get_links_as("member-a@example.test", "sid-member", "site-a")
		self.assertEqual(len(self.activities), 1)

	def test_owner_of_another_company_and_a_late_request_are_refused(self):
		self.start("org-a", "org-b")
		self.press.clock_time += timedelta(days=10)
		self.sign_in("owner-b@example.test")

		with self.assertRaises(closure_base.PermissionDenied):
			self.get_links_as("owner-b@example.test", "sid-new-owner-b@example.test", "site-a")
		for site in ("site-a", "missing-site", None):
			with self.subTest(site=site), self.assertRaises(closure_base.PermissionDenied):
				self.download.get_backup_links(site)
		# The withdrawal period ends after 30 days here: the owner's own download stops too.
		self.press.clock_time += timedelta(days=23)
		with self.assertRaises(closure_base.PermissionDenied):
			self.get_links_as("owner-b@example.test", "sid-new-owner-b@example.test", "site-b")
		with self.assertRaises(closure_base.PermissionDenied):
			self.sign_in("owner-a@example.test")
		self.assertEqual((self.activities, self.links), ([], []))

	def test_authorization_and_audit_use_the_same_locked_closure(self):
		self.start("org-a")
		self.sign_in("owner-a@example.test")
		read = self.framework.db.get_value
		locked = []

		def record_read(doctype, name, fields, **options):
			if options.get("for_update"):
				locked.append(doctype)
			return read(doctype, name, fields, **options)

		self.framework.db.get_value = record_read
		self.get_links_as("owner-a@example.test", "sid-new-owner-a@example.test", "site-a")
		self.assertEqual(locked, ["Team", closure_base.CLOSURE_DOCTYPE, "Site"])
		self.assertEqual(len(self.activities), 1)

	def test_site_transferred_before_the_lock_cannot_be_downloaded(self):
		self.start("org-a")
		self.sign_in("owner-a@example.test")
		read = self.framework.db.get_value

		def current_owner(doctype, name, fields, **options):
			if doctype == "Site" and options.get("for_update"):
				return "team-b"
			return read(doctype, name, fields, **options)

		self.framework.db.get_value = current_owner
		with self.assertRaises(closure_base.PermissionDenied):
			self.get_links_as("owner-a@example.test", "sid-new-owner-a@example.test", "site-a")
		self.assertEqual((self.activities, self.links), ([], []))
