# SPDX-License-Identifier: MIT
"""Per-site maintenance window for record writes (CC-77).

Each company runs on its own Frappe site, so the window lives in that site's configuration:

	"maintenance_window": {"start": "02:00", "end": "04:00", "timezone": "Europe/Istanbul"}

`start` and `end` are local wall-clock times in `timezone`. Without `timezone` the site's system time
zone applies. A window whose end is earlier than its start crosses midnight. Writes are refused only
while the local time is inside `[start, end)`. Other sites keep writing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import frappe

CONFIG_KEY = "maintenance_window"
TRANSLATION_CONTEXT = "platform_core.maintenance_window"
BLOCKED_MESSAGE = "This site is under maintenance. Try saving again after the maintenance window."
# Frappe runs these site maintenance steps itself. They must keep writing inside the window.
_MAINTENANCE_FLAGS = ("in_migrate", "in_install", "in_patch")
_CLOCK_TEXT = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class MaintenanceWindowActive(frappe.ValidationError):
	"""Raised when a record write arrives inside the site's maintenance window."""

	http_status_code = 503


def _clock(raw: object, field: str) -> time:
	match = _CLOCK_TEXT.match(raw) if isinstance(raw, str) else None
	if not match:
		raise ValueError(f"maintenance_window.{field} must be HH:MM")
	return time(int(match.group(1)), int(match.group(2)))


def _zone(raw: object) -> ZoneInfo:
	if not isinstance(raw, str) or not raw:
		raise ValueError("maintenance_window.timezone must be an IANA time zone name")
	try:
		return ZoneInfo(raw)
	except (ZoneInfoNotFoundError, ValueError) as error:
		raise ValueError("maintenance_window.timezone must be an IANA time zone name") from error


@dataclass(frozen=True, slots=True)
class MaintenanceWindow:
	"""A daily local time range in one time zone."""

	start: time
	end: time
	zone: ZoneInfo

	@classmethod
	def from_config(cls, raw: object, *, default_timezone: str) -> MaintenanceWindow:
		if not isinstance(raw, dict):
			raise ValueError("maintenance_window must be an object")
		start = _clock(raw.get("start"), "start")
		end = _clock(raw.get("end"), "end")
		if start == end:
			raise ValueError("maintenance_window.start and end must differ")
		return cls(start=start, end=end, zone=_zone(raw.get("timezone") or default_timezone))

	def contains(self, moment: datetime) -> bool:
		"""True when the aware instant `moment` falls inside the local window."""
		if moment.tzinfo is None or moment.utcoffset() is None:
			raise ValueError("moment must carry a time zone")
		local = moment.astimezone(self.zone).time().replace(tzinfo=None)
		if self.start < self.end:
			return self.start <= local < self.end
		return local >= self.start or local < self.end


class SiteWindowSource(Protocol):
	"""Port that returns one site's maintenance window settings."""

	def window_settings(self, site: str) -> tuple[object, str]:
		"""Return `(raw maintenance_window value, site system time zone)`."""


class FrappeSiteWindowSource:
	"""Reads the window from the site configuration of the given company site."""

	def window_settings(self, site: str) -> tuple[object, str]:
		conf = frappe.conf if site == getattr(frappe.local, "site", None) else frappe.get_conf(site)
		raw = conf.get(CONFIG_KEY) if hasattr(conf, "get") else None
		return raw, frappe.utils.get_system_timezone() or "UTC"


class MaintenanceWriteGuard:
	"""Decides whether a site's record writes are paused at a given instant."""

	def __init__(self, source: SiteWindowSource, clock) -> None:
		self._source = source
		self._clock = clock

	def window(self, site: str) -> MaintenanceWindow | None:
		raw, default_timezone = self._source.window_settings(site)
		if raw in (None, {}, ""):
			return None
		# A malformed setting must not lock a company out of its site. It is ignored.
		try:
			return MaintenanceWindow.from_config(raw, default_timezone=default_timezone)
		except ValueError:
			return None

	def is_paused(self, site: str) -> bool:
		window = self.window(site)
		return window is not None and window.contains(self._clock())

	def check_write(self, site: str) -> None:
		if self.is_paused(site):
			frappe.throw(frappe._(BLOCKED_MESSAGE, context=TRANSLATION_CONTEXT), MaintenanceWindowActive)


def _utc_now() -> datetime:
	return datetime.now(UTC)


def default_guard() -> MaintenanceWriteGuard:
	return MaintenanceWriteGuard(FrappeSiteWindowSource(), clock=lambda: _utc_now())


def guard_document(doc, method=None, *args, **kwargs) -> None:
	"""Record hook: refuse insert, save, submit, cancel, rename and delete inside the window."""
	if any(getattr(frappe.flags, flag, False) for flag in _MAINTENANCE_FLAGS):
		return
	default_guard().check_write(frappe.local.site)
