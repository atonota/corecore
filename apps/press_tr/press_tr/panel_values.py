# SPDX-License-Identifier: AGPL-3.0
"""Page limits and UTC times of the panel read endpoints.

A Frappe Datetime field holds the local time of the site without an offset. The panel shows times in
the reader's own time zone, so its read endpoints send UTC with ``Z``.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import frappe
from frappe import _

MAX_LIMIT = 50
MAX_START = 10000


def _site_zone() -> ZoneInfo:
	return ZoneInfo(frappe.utils.get_system_timezone())


def to_site_time(instant: datetime) -> datetime:
	"""Turn an aware time into the value of a Datetime field."""
	return instant.astimezone(_site_zone()).replace(tzinfo=None)


def utc_text(stored) -> str | None:
	"""Turn the value of a Datetime field into a UTC text, or an empty value into ``None``."""
	if not stored:
		return None
	moment = frappe.utils.get_datetime(stored).replace(tzinfo=_site_zone())
	return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def page_bounds(limit, start, max_limit: int = MAX_LIMIT) -> tuple[int, int]:
	"""Return the checked page, or refuse a page that is too large or malformed."""
	if type(limit) is not int or not 1 <= limit <= max_limit or type(start) is not int:
		frappe.throw(_("The page of the list is not valid.", context="press_tr"), frappe.ValidationError)
	if not 0 <= start <= MAX_START:
		frappe.throw(_("The page of the list is not valid.", context="press_tr"), frappe.ValidationError)
	return limit, start
