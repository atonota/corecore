# SPDX-License-Identifier: AGPL-3.0
"""Exercise the identity-sync endpoint and Press completion events with invented sites."""

import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import test_cc_30 as base


class ClosureArchiveTest(unittest.TestCase):
	setUp = base.OrganizationClosureTest.setUp
	close_event = base.OrganizationClosureTest.close_event

	def start(self, days=180, wait=32):
		self.jobs = []
		self.sites = {}
		self.backups = {}
		for name, team in (("a.test", "team-a"), ("b.test", "team-a"), ("other.test", "team-b")):
			backup = SimpleNamespace(
				name=name + "-copy", site=name, status="Pending", offsite=1, with_files=1
			)
			self.backups[backup.name] = backup
			self.sites[name] = SimpleNamespace(
				name=name, team=team, status="Active", backup=Mock(return_value=backup), archive=Mock()
			)
		f = self.framework
		periods = {"custom_ptr_closure_withdrawal_days": 32, "custom_ptr_backup_erasure_days": days}
		f.db.get_single_value = lambda dt, field: periods[field]
		f.log_error = Mock()
		f.flags = {}
		f.set_user = lambda user: setattr(f.session, "user", user)
		f.enqueue = lambda method, enqueue_after_commit, **kw: self.jobs.append((method, kw))
		f.get_all = lambda dt, **kw: (
			[
				s.name
				for s in self.sites.values()
				if s.team == kw["filters"]["team"]
				and kw["filters"].get("status", s.status) in (s.status, ["!=", "Archived"])
			]
			if dt == "Site"
			else self.due_closures(kw["filters"]["withdraw_until"])
			if "withdraw_until" in kw.get("filters", {})
			else self.press.get_all(dt, **kw)
		)
		f.get_doc = lambda dt, name=None, **kw: (
			self.sites[name]
			if dt == "Site"
			else self.backups[name]
			if dt == "Site Backup"
			else self.press.get_doc(dt, name, **kw)
		)
		f.db.get_value = lambda dt, key, *args, **kw: (
			self.sites[key].team if dt == "Site" else self.press.get_value(dt, key, *args, **kw)
		)
		self.close_event("org-a")
		self.record = next(iter(self.press.records.values()))
		self.closed_on = self.press.clock_time.date()
		# CC-P762: the archive starts only after the 32 day withdrawal period.
		self.press.clock_time += timedelta(days=wait)
		self.closure.start_due_archives()

	def due_closures(self, condition):
		self.assertEqual(condition[0], "<=")
		cutoff = condition[1]
		return [
			SimpleNamespace(**r)
			for r in self.press.records.values()
			if r["delete_on"] and r["withdraw_until"] and r["withdraw_until"] <= cutoff
		]

	def drain(self):
		while self.jobs:
			method, kw = self.jobs.pop(0)
			method(**kw)

	def complete(self, name):
		backup = self.backups[name + "-copy"]
		backup.status = "Success"
		backup.files_availability = "Available"
		backup.remote_database_file = "db"
		backup.remote_private_file = "private"
		backup.remote_public_file = "public"
		self.closure.on_remote_file(SimpleNamespace(site=name))
		self.drain()

	def test_archives_only_team_sites_after_confirmed_offsite_copies(self):
		self.start()
		self.drain()
		for name in ("a.test", "b.test"):
			site = self.sites[name]
			site.backup.assert_called_once_with(with_files=True, offsite=True, force=True)
			site.archive.assert_not_called()
			self.complete(name)
			self.complete(name)
			site.archive.assert_called_once()
		self.sites["other.test"].backup.assert_not_called()
		self.sites["other.test"].archive.assert_not_called()

	def test_deletion_date_uses_press_setting(self):
		self.start()
		self.assertEqual(self.record["delete_on"], self.closed_on + timedelta(days=32 + 180))
		self.assertFalse(self.record["legal_hold"])

	def test_custom_retention_survives_duplicate_event(self):
		self.start(200)
		self.close_event("org-a")
		self.drain()
		self.assertEqual(self.record["delete_on"], self.closed_on + timedelta(days=32 + 200))
		self.sites["a.test"].backup.assert_called_once()

	def test_failed_backup_is_logged_without_archiving(self):
		self.start()
		self.drain()
		backup = self.backups["a.test-copy"]
		backup.status = "Failure"
		self.closure.on_backup_update(backup)
		self.drain()
		self.framework.log_error.assert_called_once()
		self.sites["a.test"].archive.assert_not_called()

	def test_reopened_team_keeps_sites(self):
		self.start()
		self.drain()
		self.press.teams["team-a"]["enabled"] = 1
		self.complete("a.test")
		self.sites["a.test"].archive.assert_not_called()

	def test_backup_exception_leaves_site_intact_and_logs_failure(self):
		self.start()
		self.sites["a.test"].backup.side_effect = RuntimeError("storage offline")
		with self.assertRaises(RuntimeError):
			self.drain()
		self.framework.log_error.assert_called_once()
		self.sites["a.test"].archive.assert_not_called()
		self.assertNotEqual(self.framework.session.user, "Administrator")

	def test_incomplete_copy_is_not_archived(self):
		self.start()
		self.drain()
		self.backups["a.test-copy"].offsite = 0
		self.complete("a.test")
		self.framework.log_error.assert_called_once()
		self.sites["a.test"].archive.assert_not_called()
