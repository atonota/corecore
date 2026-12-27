# SPDX-License-Identifier: AGPL-3.0
"""CW-P47: keep the sent service announcements, so the panel can show them as a band.

``press_tr.status_pages.send_status_announcement`` stores each outage, maintenance and recovery
notice here before it queues the emails. A signed-in customer reads the active and upcoming ones
through ``press_tr.api.announcements.list_service_announcements``.

- An outage stays active until a recovery of the same service is announced.
- A maintenance is shown until its planned end.
- A recovery is shown for ``RECOVERY_SHOWN_HOURS``.
"""

import hashlib
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import frappe

from press_tr.panel_values import to_site_time, utc_text

ANNOUNCEMENT_DOCTYPE = "PTR Status Announcement"
STATUS_PAGE_KEY = "press_status_page_url"
RECOVERY_SHOWN_HOURS = 24
MAX_SHOWN = 20


def record(announcement, event_key: str) -> bool:
	"""Store one announcement once. Return ``False`` when this event is already stored."""
	announcement_key = hashlib.sha256(event_key.encode("utf-8")).hexdigest()
	if frappe.db.exists(ANNOUNCEMENT_DOCTYPE, announcement_key):
		return False
	ends_at = shown_until = None
	if announcement.kind == "outage":
		starts_at = to_site_time(announcement.started_at)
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
	"""Return the active and upcoming announcements, the latest start first."""
	rows = frappe.get_all(
		ANNOUNCEMENT_DOCTYPE,
		or_filters=[
			["shown_until", "is", "not set"],
			["shown_until", ">", frappe.utils.now_datetime()],
		],
		fields=["name", "kind", "service", "starts_at", "ends_at"],
		order_by="starts_at desc, name asc",
		limit=MAX_SHOWN,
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
