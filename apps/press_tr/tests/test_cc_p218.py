# SPDX-License-Identifier: AGPL-3.0
"""CC-P218 (SA-13): Press reads the suspension and archival periods from "Press Settings".

Press v0.154.1 keeps the periods as constants. The functions below copy the Press code that uses them:
``press/press/doctype/team/suspend_sites.py`` (``SUSPENSION_DAYS``, ``execute``),
``press/press/doctype/site/site.py`` (``ARCHIVE_AFTER_SUSPEND_DAYS``, ``NOTIFY_BEFORE_ARCHIVAL_DAYS``)
and ``press/press/doctype/site_backup/site_backup.py`` (six-month cutoff of the retention job).
Each test runs the press_tr ``before_job`` hook the way Frappe 16 runs it for a scheduled job, then
calls the Press job. All teams, sites and dates are made up.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p218.py' -v
"""

import ast
import sys
import unittest
from datetime import date, datetime, timedelta
from types import FunctionType, ModuleType

from rate_stubs import APP_ROOT, FakeFrappe, Rejected, load

SETTINGS = "Press Settings"
RUN_SCHEDULED_JOB = "frappe.core.doctype.scheduled_job_type.scheduled_job_type.run_scheduled_job"
SUSPEND_JOB = "press.press.doctype.team.suspend_sites.execute"
ARCHIVE_JOB = "press.press.doctype.site.site.archive_suspended_sites"
NOTIFY_JOB = "press.press.doctype.site.site.notify_sites_before_archival"
RETENTION_JOB = (
	"press.press.doctype.site_backup.site_backup.delete_backups_for_archived_sites_after_retention"
)
NOW = datetime(2026, 12, 26, 9, 0)

# The functions below copy Press v0.154.1. ``setUp`` binds each one to its own fake Press module, so
# the names they read (``SUSPENSION_DAYS``, ``frappe`` and the rest) come from that module.


def execute():
	"""press/press/doctype/team/suspend_sites.py ``execute``, without the e-mail."""
	today = getdate()  # noqa: F821
	first_day_of_month = get_first_day(today)  # noqa: F821
	fifteenth_day_of_month = add_days(first_day_of_month, SUSPENSION_DAYS)  # noqa: F821

	if today >= first_day_of_month and today <= fifteenth_day_of_month:
		return

	for team_row in get_teams_with_unpaid_invoices()[:30]:  # noqa: F821
		suspended.append(team_row)  # noqa: F821


def archive_suspended_sites():
	"""press/press/doctype/site/site.py ``archive_suspended_sites``: the archive threshold."""
	return frappe.utils.add_to_date(frappe.utils.now(), days=-ARCHIVE_AFTER_SUSPEND_DAYS)  # noqa: F821


def notify_sites_before_archival():
	"""press/press/doctype/site/site.py ``notify_sites_before_archival``: both thresholds."""
	notify_threshold = frappe.utils.add_to_date(  # noqa: F821
		frappe.utils.now(),  # noqa: F821
		days=-(ARCHIVE_AFTER_SUSPEND_DAYS - NOTIFY_BEFORE_ARCHIVAL_DAYS),  # noqa: F821
	)
	archive_threshold = frappe.utils.add_to_date(frappe.utils.now(), days=-ARCHIVE_AFTER_SUSPEND_DAYS)  # noqa: F821
	return notify_threshold, archive_threshold, NOTIFY_BEFORE_ARCHIVAL_DAYS  # noqa: F821


def delete_backups_for_archived_sites_after_retention():
	"""press/press/doctype/site_backup/site_backup.py: the cutoff of the retention job."""
	cutoff_date = frappe.utils.add_to_date(frappe.utils.now(), months=-6)  # noqa: F821
	return cutoff_date


# Press module -> its v0.154.1 constants and the copied functions
PRESS_MODULES = {
	"press.press.doctype.team.suspend_sites": ({"SUSPENSION_DAYS": 14}, (execute,)),
	"press.press.doctype.site.site": (
		{"ARCHIVE_AFTER_SUSPEND_DAYS": 21, "NOTIFY_BEFORE_ARCHIVAL_DAYS": 2},
		(archive_suspended_sites, notify_sites_before_archival),
	),
	"press.press.doctype.site_backup.site_backup": ({}, (delete_backups_for_archived_sites_after_retention,)),
}


def add_to_date(day, months=0, days=0):
	month = day.month - 1 + months
	shifted = day.replace(year=day.year + month // 12, month=month % 12 + 1)
	return shifted + timedelta(days=days)


class LifecyclePeriodsTest(unittest.TestCase):
	def setUp(self):
		self.store = FakeFrappe(self)
		self.press = {}
		self.suspended = []
		extra = {name: ModuleType(name) for name in PRESS_MODULES}
		(self.periods,) = load(self, self.store, "press_tr.lifecycle_periods", extra_modules=extra)
		frappe = sys.modules["frappe"]
		frappe.utils.add_to_date = add_to_date
		frappe.utils.now = lambda: NOW
		frappe.utils.get_first_day = lambda day: day.replace(day=1)
		for name, (constants, functions) in PRESS_MODULES.items():
			module = extra[name]
			module.__dict__.update(
				constants,
				frappe=frappe,
				getdate=frappe.utils.getdate,
				add_days=frappe.utils.add_days,
				get_first_day=frappe.utils.get_first_day,
				get_teams_with_unpaid_invoices=lambda: [{"team": "team-unpaid@example.test"}],
				suspended=self.suspended,
			)
			for function in functions:
				setattr(module, function.__name__, FunctionType(function.__code__, module.__dict__))
			self.press[name.rsplit(".", 1)[1]] = module

	def set_periods(self, **fields):
		for field, period in fields.items():
			self.store.set_single_value(SETTINGS, field, period)

	def run_press_job(self, job_type):
		"""Run the hook and then the Press job, in Frappe 16 order (``execute_job``, ``run_scheduled_job``)."""
		self.periods.before_job(
			method=RUN_SCHEDULED_JOB,
			kwargs={"scheduled_job_type": job_type, "job_type": job_type},
			transaction_type="job",
		)
		module_name, function = job_type.rsplit(".", 1)
		return getattr(sys.modules[module_name], function)()

	def suspension_days_of_month(self):
		days = []
		for day in range(1, 29):
			self.store.today = date(2027, 1, day)
			self.suspended.clear()
			self.run_press_job(SUSPEND_JOB)
			if self.suspended:
				days.append(day)
		return days

	def test_unpaid_team_is_suspended_on_day_10_when_the_setting_is_10(self):
		self.set_periods(ptr_suspension_day=10)
		days = self.suspension_days_of_month()
		self.assertEqual(days[0], 10)
		self.assertNotIn(9, days)

	def test_blank_fields_keep_the_press_default_periods(self):
		self.set_periods(
			ptr_suspension_day=0,
			ptr_archive_after_suspension_days=None,
			ptr_archive_notice_days=0,
			ptr_archived_backup_retention_days=0,
		)
		self.assertEqual(self.suspension_days_of_month()[0], 16)
		self.assertEqual(self.run_press_job(ARCHIVE_JOB), NOW - timedelta(days=21))
		self.assertEqual(
			self.run_press_job(NOTIFY_JOB),
			(NOW - timedelta(days=19), NOW - timedelta(days=21), 2),
		)
		self.assertEqual(self.run_press_job(RETENTION_JOB), datetime(2026, 6, 26, 9, 0))

	def test_archive_warning_and_retention_periods_come_from_the_settings(self):
		self.set_periods(
			ptr_archive_after_suspension_days=30,
			ptr_archive_notice_days=5,
			ptr_archived_backup_retention_days=90,
		)
		self.assertEqual(self.run_press_job(ARCHIVE_JOB), NOW - timedelta(days=30))
		self.assertEqual(
			self.run_press_job(NOTIFY_JOB),
			(NOW - timedelta(days=25), NOW - timedelta(days=30), 5),
		)
		self.assertEqual(self.run_press_job(RETENTION_JOB), NOW - timedelta(days=90))
		# The retention job leaves every other date call of Press unchanged.
		self.assertEqual(sys.modules["frappe"].utils.add_to_date(NOW, months=-6), datetime(2026, 6, 26, 9, 0))

	def test_clearing_a_field_gives_the_press_value_back_to_a_running_worker(self):
		self.set_periods(ptr_suspension_day=10, ptr_archive_after_suspension_days=30)
		self.run_press_job(SUSPEND_JOB)
		self.run_press_job(ARCHIVE_JOB)
		self.set_periods(ptr_suspension_day=0, ptr_archive_after_suspension_days=0)
		self.run_press_job(SUSPEND_JOB)
		self.assertEqual(self.press["suspend_sites"].SUSPENSION_DAYS, 14)
		self.assertEqual(self.run_press_job(ARCHIVE_JOB), NOW - timedelta(days=21))

	def test_other_jobs_leave_the_press_constants_alone(self):
		self.set_periods(ptr_suspension_day=10)
		self.periods.before_job(
			method="press.press.doctype.site.site.other", kwargs={}, transaction_type="job"
		)
		self.assertEqual(self.press["suspend_sites"].SUSPENSION_DAYS, 14)

	def test_settings_validation_rejects_periods_press_cannot_use(self):
		cases = (
			({"ptr_suspension_day": 1}, "The suspension day must be between 2 and 28."),
			({"ptr_suspension_day": 29}, "The suspension day must be between 2 and 28."),
			({"ptr_archived_backup_retention_days": -1}, "A period cannot be negative."),
			({"ptr_archive_notice_days": 21}, "The archive warning must come before the archive day."),
			(
				{"ptr_archive_after_suspension_days": 5, "ptr_archive_notice_days": 5},
				"The archive warning must come before the archive day.",
			),
		)
		for fields, message in cases:
			with self.subTest(fields=fields), self.assertRaisesRegex(Rejected, message):
				self.periods.validate_settings(self.store.get_doc({"doctype": SETTINGS, **fields}))
		self.periods.validate_settings(
			self.store.get_doc({"doctype": SETTINGS, "ptr_suspension_day": 10, "ptr_archive_notice_days": 5})
		)


class LifecycleHooksTest(unittest.TestCase):
	def test_hooks_install_the_fields_validate_them_and_run_before_each_job(self):
		tree = ast.parse((APP_ROOT / "press_tr" / "hooks.py").read_text())
		hooks = {
			node.targets[0].id: ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign)
			and isinstance(node.targets[0], ast.Name)
			and node.targets[0].id in {"after_install", "after_migrate", "before_job", "doc_events"}
		}
		self.assertIn("press_tr.lifecycle_periods.sync_settings_fields", hooks["after_install"])
		self.assertIn("press_tr.lifecycle_periods.sync_settings_fields", hooks["after_migrate"])
		self.assertIn("press_tr.lifecycle_periods.before_job", hooks["before_job"])
		self.assertEqual(
			hooks["doc_events"][SETTINGS], {"validate": "press_tr.lifecycle_periods.validate_settings"}
		)


if __name__ == "__main__":
	unittest.main()
