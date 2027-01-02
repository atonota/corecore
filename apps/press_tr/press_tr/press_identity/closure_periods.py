# SPDX-License-Identifier: AGPL-3.0
"""CC-P761: the two closure periods and the deletion date of an organization closure.

The withdrawal period (default 32 days) and the backup erasure period (default 180 days) are two
Press Settings fields. They are the same in every country. The published contract keeps backups at
least six calendar months after closure, so old records never get an earlier date than that.
"""

from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe import _

WITHDRAWAL_DAYS = "custom_ptr_closure_withdrawal_days"
BACKUP_ERASURE_DAYS = "custom_ptr_backup_erasure_days"
CONTRACT_MONTHS = 6
DEFAULT_WITHDRAWAL_DAYS = 32
DEFAULT_BACKUP_ERASURE_DAYS = 180


def period_days(field: str) -> int:
	"""A positive period from Press Settings. Only an empty value uses the field default, so 0 fails."""
	days = frappe.db.get_single_value("Press Settings", field)
	if days is None or days == "":
		days = frappe.get_meta("Press Settings").get_field(field).default
	return positive_days(days)


def positive_days(days) -> int:
	try:
		days = int(days)
	except (TypeError, ValueError):
		days = 0
	if days <= 0:
		frappe.throw(_("Set a positive closure period.", context="press_tr"))
	return days


def withdrawal_end(closed_at: datetime) -> datetime:
	"""CC-P762: the single end of the withdrawal period. Press uses it and sends it to the site."""
	return closed_at + timedelta(days=period_days(WITHDRAWAL_DAYS))


def withdrawal_end_utc(end: datetime) -> str:
	"""The end in UTC with its zone. Press and the company site may keep different system times."""
	from frappe.utils import get_system_timezone

	end = end.replace(tzinfo=ZoneInfo(get_system_timezone()))
	return end.astimezone(UTC).isoformat()


def deletion_date(closed_at: datetime, end: datetime) -> date:
	"""The first date: the backup erasure period after the withdrawal period ends.

	The archive deletes the live data after the withdrawal period. When it ends, archived_deletion_date
	moves this date to the backup erasure period after that day. Short periods never give a date
	before six calendar months after closure.
	"""
	closed = closed_at.date()
	days = period_days(BACKUP_ERASURE_DAYS)
	return max(end.date() + timedelta(days=days), add_calendar_months(closed, CONTRACT_MONTHS))


def add_calendar_months(day: date, months: int) -> date:
	"""The same day ``months`` later, or the last day of a shorter month."""
	month = day.month - 1 + months
	year, month = day.year + month // 12, month % 12 + 1
	return day.replace(year=year, month=month, day=min(day.day, monthrange(year, month)[1]))


def archived_deletion_date(closed_at: datetime, archived_on: date, current: date | None) -> date:
	"""CC-P763: the backup erasure period after the day the archive of the last site ended.

	The date never moves earlier than the current one or six calendar months after closure.
	"""
	days = period_days(BACKUP_ERASURE_DAYS)
	dates = [archived_on + timedelta(days=days), add_calendar_months(closed_at.date(), CONTRACT_MONTHS)]
	if current:
		dates.append(current.date() if isinstance(current, datetime) else current)
	return max(dates)
