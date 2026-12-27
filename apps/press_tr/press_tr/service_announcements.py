# SPDX-License-Identifier: AGPL-3.0
"""CW-P47: keep the sent service announcements, so the panel can show them as a band.

``press_tr.status_pages.send_status_announcement`` queues the emails first. When the operator
passes ``show_in_panel=True``, a background job stores the notice here after the commit. Every
signed-in customer reads the active and upcoming ones through
``press_tr.api.announcements.list_service_announcements``.

- An outage stays active until a recovery with the same service name is stored, in any order.
- A maintenance is shown until its planned end.
- A recovery is shown for ``RECOVERY_SHOWN_HOURS``.
"""

import hashlib
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import frappe
from frappe import _

from press_tr.panel_values import to_site_time, utc_text

ANNOUNCEMENT_DOCTYPE = "PTR Status Announcement"
STATUS_PAGE_KEY = "press_status_page_url"
RECOVERY_SHOWN_HOURS = 24
MAX_SHOWN = 20


def publish_after_commit(announcement, event_key: str) -> None:
	"""Queue the panel record. The job starts after the commit, so it cannot undo the queued emails."""
	try:
		frappe.enqueue(
			"press_tr.service_announcements.publish",
			queue="short",
			enqueue_after_commit=True,
			announcement=announcement,
			event_key=event_key,
		)
	except Exception as error:
		_log_failure(error)


def publish(announcement, event_key: str) -> None:
	"""Background job: store the announcement in its own transaction."""
	try:
		record(announcement, event_key)
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
		# The Frappe worker rolls back and runs the job again for these two errors.
		raise
	except Exception as error:
		_log_failure(error, rollback=True)


def _log_failure(error: Exception, *, rollback: bool = False) -> None:
	# The error text can hold the stored values, so only its type is logged.
	reason = type(error).__name__
	try:
		if rollback:
			frappe.db.rollback()
		frappe.log_error(title=_("Panel announcement was not stored", context="press_tr"), message=reason)
	except Exception:
		frappe.logger("press_tr").error("Panel announcement was not stored: %s", reason)


def record(announcement, event_key: str) -> bool:
	"""Store one announcement once. Return ``False`` when this event is already stored."""
	announcement_key = hashlib.sha256(event_key.encode("utf-8")).hexdigest()
	if frappe.db.exists(ANNOUNCEMENT_DOCTYPE, announcement_key):
		if announcement.kind == "recovery":
			# A resent recovery repairs an outage that was stored at the same moment.
			_close_outages(announcement.service, to_site_time(announcement.resolved_at))
		return False
	ends_at = shown_until = None
	if announcement.kind == "outage":
		starts_at = to_site_time(announcement.started_at)
		# The recovery can be stored first, for example when operations send both notices late.
		shown_until = _first_recovery(announcement.service, starts_at)
	elif announcement.kind == "maintenance":
		starts_at = to_site_time(announcement.starts_at)
		ends_at = shown_until = to_site_time(announcement.ends_at)
	else:
		starts_at = to_site_time(announcement.resolved_at)
		shown_until = to_site_time(announcement.resolved_at + timedelta(hours=RECOVERY_SHOWN_HOURS))
	frappe.get_doc(
		{
			"doctype": ANNOUNCEMENT_DOCTYPE,
			"announcement_key": announcement_key,
			"kind": announcement.kind,
			"service": announcement.service,
			"starts_at": starts_at,
			"ends_at": ends_at,
			"shown_until": shown_until,
		}
	).insert()
	if announcement.kind == "recovery":
		_close_outages(announcement.service, starts_at)
	return True


def _first_recovery(service: str, started_at: datetime) -> datetime | None:
	recovered = frappe.get_all(
		ANNOUNCEMENT_DOCTYPE,
		filters={"kind": "recovery", "service": service, "starts_at": [">=", started_at]},
		pluck="starts_at",
		order_by="starts_at asc",
		limit=1,
	)
	return recovered[0] if recovered else None


def _close_outages(service: str, resolved_at: datetime) -> None:
	# list-limit: the open outages of one service.
	for name in frappe.get_all(
		ANNOUNCEMENT_DOCTYPE,
		filters={
			"kind": "outage",
			"service": service,
			"starts_at": ["<=", resolved_at],
			"shown_until": ["is", "not set"],
		},
		pluck="name",
	):
		frappe.db.set_value(ANNOUNCEMENT_DOCTYPE, name, "shown_until", resolved_at)


def status_page_url() -> str | None:
	"""Return the configured public status page, or ``None``. Only a plain https address is used."""
	configured = frappe.conf.get(STATUS_PAGE_KEY)
	if not isinstance(configured, str) or any(ord(char) <= 32 or ord(char) == 127 for char in configured):
		return None
	try:
		address = urlsplit(configured)
		if address.scheme != "https" or not address.hostname or address.username or address.password:
			return None
	except ValueError:
		return None
	return configured


def list_shown() -> dict:
	"""Return the open outages, then other active announcements, then the next planned maintenance."""
	now = frappe.utils.now_datetime()
	rows: list[dict] = []
	# Each group only fills the rows that the earlier groups left, so a plan never hides an outage.
	for filters, order_by in (
		({"shown_until": ["is", "not set"]}, "starts_at desc, name asc"),
		({"shown_until": [">", now], "starts_at": ["<=", now]}, "starts_at desc, name asc"),
		({"shown_until": [">", now], "starts_at": [">", now]}, "starts_at asc, name asc"),
	):
		if len(rows) == MAX_SHOWN:
			break
		rows += frappe.get_all(
			ANNOUNCEMENT_DOCTYPE,
			filters=filters,
			fields=["name", "kind", "service", "starts_at", "ends_at"],
			order_by=order_by,
			limit=MAX_SHOWN - len(rows),
		)
	return {
		"announcements": [
			{
				"name": row["name"],
				"kind": row["kind"],
				"service": row["service"],
				"starts_at": utc_text(row["starts_at"]),
				"ends_at": utc_text(row["ends_at"]),
			}
			for row in rows
		],
		"status_page_url": status_page_url(),
	}
