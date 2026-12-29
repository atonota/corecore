# SPDX-License-Identifier: AGPL-3.0
"""CC-P761: the two closure periods and the deletion date of an organization closure.

The withdrawal period (default 32 days) and the backup erasure period (default 180 days) are two
Press Settings fields. They are the same in every country. The published contract keeps backups at
least six calendar months after closure, so old records never get an earlier date than that.
"""

from calendar import monthrange
from datetime import date, datetime, timedelta

import frappe
from frappe import _

WITHDRAWAL_DAYS = "custom_ptr_closure_withdrawal_days"
BACKUP_ERASURE_DAYS = "custom_ptr_backup_erasure_days"
CONTRACT_MONTHS = 6


def period_days(field: str) -> int:
	"""A positive period from Press Settings. An empty value uses the field default."""
	days = frappe.db.get_single_value("Press Settings", field)
	if not days:
		days = frappe.get_meta("Press Settings").get_field(field).default
	if int(days) <= 0:
		frappe.throw(_("Set a positive closure period.", context="press_tr"))
	return int(days)


def deletion_date(closed_at: datetime) -> date:
	"""Backups are deleted when the backup erasure period after the withdrawal period ends."""
	return closed_at.date() + timedelta(days=period_days(WITHDRAWAL_DAYS) + period_days(BACKUP_ERASURE_DAYS))


def add_calendar_months(day: date, months: int) -> date:
	"""The same day ``months`` later, or the last day of a shorter month."""
	month = day.month - 1 + months
	year, month = day.year + month // 12, month % 12 + 1
	return day.replace(year=year, month=month, day=min(day.day, monthrange(year, month)[1]))
