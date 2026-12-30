# SPDX-License-Identifier: AGPL-3.0
"""CC-P761: the closure periods and the real erasure setting (CC-P760, part 1).

Two periods replace the 30 day retention setting: a 32 day withdrawal period and a 180 day backup
erasure period. Real erasure starts turned off. While it is off, the manual erasure endpoint refuses
and deletes nothing. A migration keeps old deletion dates at least six calendar months after closure.
The tests reuse the in-memory Press of CC-30 and CC-P225. All data is invented.
"""

import json
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import test_cc_30 as closure_base
import test_cc_p224 as archive_base
import test_cc_p225 as erasure_base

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
		self.assertEqual({row["files_availability"] for row in self.press.tables["Site Backup"]}, {"Available"})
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
			"press_tr.press_identity.closure_periods", erasure_base.APP / "press_identity" / "closure_periods.py"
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
		self.assertEqual(
			removed, [("Custom Field", "Press Settings-custom_ptr_closure_retention_days")] * 2
		)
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
		self.assertEqual(repeated["withdraw_until"], (closed_at + timedelta(days=32)).isoformat())
		for wrong in ("on", -1, "-5"):
			with self.subTest(wrong=wrong), self.assertRaises(Exception) as refused:
				self.framework.db.get_single_value = lambda dt, field, wrong=wrong: wrong
				self.closure.start_due_archives()
			self.assertIn("positive", str(refused.exception))
		self.assert_sites_untouched()


if __name__ == "__main__":
	unittest.main()
