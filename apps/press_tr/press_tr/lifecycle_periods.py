# SPDX-License-Identifier: AGPL-3.0
"""CC-P218 (SA-13): read the suspension and archival periods of Press from "Press Settings".

Press v0.154.1 keeps these periods as code constants. ``before_job`` sets the constant of a Press
scheduled job right before Frappe resolves and runs that job. A blank field (0) gives Press's own
value back. Press code is not modified.

Frappe 16 runs ``before_job`` hooks first. Only then ``run_scheduled_job`` reads the Press method
through ``frappe.get_attr``, so the values set here reach the job.
"""

from contextlib import contextmanager
from importlib import import_module

import frappe
from frappe import _

SETTINGS = "Press Settings"
SUSPENSION_DAY = "ptr_suspension_day"
ARCHIVE_DAYS = "ptr_archive_after_suspension_days"
NOTICE_DAYS = "ptr_archive_notice_days"
RETENTION_DAYS = "ptr_archived_backup_retention_days"

SUSPEND_MODULE = "press.press.doctype.team.suspend_sites"
SITE_MODULE = "press.press.doctype.site.site"
BACKUP_MODULE = "press.press.doctype.site_backup.site_backup"
RETENTION_JOB = "delete_backups_for_archived_sites_after_retention"

# setting field -> Press module and constant
CONSTANTS = {
	SUSPENSION_DAY: (SUSPEND_MODULE, "SUSPENSION_DAYS"),
	ARCHIVE_DAYS: (SITE_MODULE, "ARCHIVE_AFTER_SUSPEND_DAYS"),
	NOTICE_DAYS: (SITE_MODULE, "NOTIFY_BEFORE_ARCHIVAL_DAYS"),
}
# Press scheduled job -> the setting fields it reads
JOBS = {
	f"{SUSPEND_MODULE}.execute": (SUSPENSION_DAY,),
	f"{SITE_MODULE}.archive_suspended_sites": (ARCHIVE_DAYS,),
	f"{SITE_MODULE}.notify_sites_before_archival": (ARCHIVE_DAYS, NOTICE_DAYS),
	f"{BACKUP_MODULE}.{RETENTION_JOB}": (RETENTION_DAYS,),
}
# Press skips day 1 and the next SUSPENSION_DAYS days, so it suspends on day SUSPENSION_DAYS + 2.
FIRST_SUSPENSION_DAY = 2
LAST_SUSPENSION_DAY = 28
# Press v0.154.1 deletes the backups of an archived site after this call's cutoff.
PRESS_RETENTION_CUTOFF = {"months": -6}


def setting(field) -> int:
	return int(frappe.db.get_single_value(SETTINGS, field) or 0)


def press_default(field) -> int:
	"""Return Press's own value of the constant, kept before press_tr first changes it."""
	module_name, constant = CONSTANTS[field]
	module = import_module(module_name)
	defaults = module.__dict__.setdefault("_press_tr_defaults", {})
	return defaults.setdefault(constant, getattr(module, constant))


def press_value(field, period) -> int:
	if field == SUSPENSION_DAY:
		return period - FIRST_SUSPENSION_DAY
	return period


def apply_constant(field) -> None:
	module_name, constant = CONSTANTS[field]
	period = setting(field)
	default = press_default(field)
	setattr(import_module(module_name), constant, press_value(field, period) if period else default)


def before_job(method=None, kwargs=None, transaction_type=None, **_hook_arguments) -> None:
	"""Set the periods for the Press scheduled job that is about to run."""
	for field in JOBS.get((kwargs or {}).get("job_type"), ()):
		if field == RETENTION_DAYS:
			wrap_retention_job()
		else:
			apply_constant(field)


def wrap_retention_job() -> None:
	module = import_module(BACKUP_MODULE)
	press_job = getattr(module, RETENTION_JOB)
	if getattr(press_job, "press_tr_wrapped", False):
		return

	def run_with_retention_setting():
		days = setting(RETENTION_DAYS)
		if not days:
			return press_job()
		with cutoff_in_days(days):
			return press_job()

	run_with_retention_setting.press_tr_wrapped = True
	setattr(module, RETENTION_JOB, run_with_retention_setting)


@contextmanager
def cutoff_in_days(days):
	"""Turn only the six-month cutoff call of the Press job into a cutoff of ``days`` days."""
	add_to_date = frappe.utils.add_to_date

	def press_tr_add_to_date(date, *args, **kwargs):
		if not args and kwargs == PRESS_RETENTION_CUTOFF:
			return add_to_date(date, days=-days)
		return add_to_date(date, *args, **kwargs)

	frappe.utils.add_to_date = press_tr_add_to_date
	try:
		yield
	finally:
		frappe.utils.add_to_date = add_to_date


def validate_settings(doc, method=None) -> None:
	"""Reject a period that Press cannot use. A blank field keeps Press's value."""
	periods = {field: int(doc.get(field) or 0) for field in (*CONSTANTS, RETENTION_DAYS)}
	if any(period < 0 for period in periods.values()):
		frappe.throw(_("A period cannot be negative.", context="press_tr"))
	day = periods[SUSPENSION_DAY]
	if day and not FIRST_SUSPENSION_DAY <= day <= LAST_SUSPENSION_DAY:
		frappe.throw(_("The suspension day must be between 2 and 28.", context="press_tr"))
	archive = periods[ARCHIVE_DAYS] or press_default(ARCHIVE_DAYS)
	notice = periods[NOTICE_DAYS] or press_default(NOTICE_DAYS)
	if notice >= archive:
		frappe.throw(_("The archive warning must come before the archive day.", context="press_tr"))


def sync_settings_fields():
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields({SETTINGS: SETTINGS_FIELDS})


SETTINGS_FIELDS = [
	{
		"fieldname": "ptr_lifecycle_section",
		"fieldtype": "Section Break",
		"label": "Suspension and Archival",
		"insert_after": "default_server_plan_type",
	},
	{
		"fieldname": SUSPENSION_DAY,
		"fieldtype": "Int",
		"label": "Suspension Day",
		"insert_after": "ptr_lifecycle_section",
		"description": "Day of the month when the sites of a team with an unpaid invoice are suspended. "
		"Leave it blank for the Press value, day 16.",
	},
	{
		"fieldname": ARCHIVE_DAYS,
		"fieldtype": "Int",
		"label": "Archive After Suspension (Days)",
		"insert_after": SUSPENSION_DAY,
		"description": "Days after suspension when a suspended site is archived. "
		"Leave it blank for the Press value, 21 days.",
	},
	{
		"fieldname": "ptr_lifecycle_column",
		"fieldtype": "Column Break",
		"insert_after": ARCHIVE_DAYS,
	},
	{
		"fieldname": NOTICE_DAYS,
		"fieldtype": "Int",
		"label": "Archive Warning (Days Before)",
		"insert_after": "ptr_lifecycle_column",
		"description": "Days before archival when the site owner gets the warning e-mail. "
		"Leave it blank for the Press value, 2 days.",
	},
	{
		"fieldname": RETENTION_DAYS,
		"fieldtype": "Int",
		"label": "Backup Retention After Archival (Days)",
		"insert_after": NOTICE_DAYS,
		"description": "Days after archival when the backups of an archived site are deleted. "
		"Leave it blank for the Press value, 6 months.",
	},
]
