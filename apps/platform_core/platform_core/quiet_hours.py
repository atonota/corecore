# SPDX-License-Identifier: MIT
"""Quiet hours for commercial messages, in the recipient's local time (CC-P308).

One settings file holds one rule for each country: `config/quiet_hours.json`. A rule keeps its
start and end as local wall times, such as 21:00 and 08:00. A rule whose start is later than its
end crosses midnight. The start is closed and the end is open: 21:00 is quiet, 08:00 is not.

- The recipient's time zone is `User.time_zone`, then the tenant's time zone.
- The recipient's country is the user's `country` default, then `System Settings.country`.
- A country without a rule has no quiet hours.

A commercial send inside the quiet hours is refused. The refusal carries the first allowed
instant in UTC. Nothing is scheduled. The caller retries at or after that instant.
A transactional message never passes through this check.

The values in the file are samples. Legal counsel sets the real hours.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import frappe

RULES_FILE = Path(__file__).parent / "config" / "quiet_hours.json"

COMMERCIAL = "commercial"
TRANSACTIONAL = "transactional"
MESSAGE_CLASSES = (TRANSACTIONAL, COMMERCIAL)
QUIET_HOURS_REASON = "QUIET_HOURS"

_WALL_TIME = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
_COUNTRY = re.compile(r"[A-Za-z]{2}")


def utc_now() -> datetime:
	return datetime.now(UTC)


def require_message_class(message_class) -> str:
	if message_class not in MESSAGE_CLASSES:
		raise ValueError(f"Message class must be one of {MESSAGE_CLASSES}: {message_class!r}")
	return message_class


def _wall_time(raw) -> time:
	if not isinstance(raw, str) or _WALL_TIME.fullmatch(raw) is None:
		raise ValueError(f"Quiet hours need a wall time in the form HH:MM: {raw!r}")
	hour, minute = raw.split(":")
	return time(int(hour), int(minute))


def _utc_text(instant: datetime) -> str:
	return instant.astimezone(UTC).replace(tzinfo=None).isoformat() + "Z"


def _first_instant_of_wall_time(local: datetime, zone: ZoneInfo) -> datetime:
	"""The first UTC instant at which the clock in `zone` shows `local` or a later time.

	A repeated wall time gives its first occurrence. A skipped wall time gives the instant
	the clocks jump, because the clock shows a later time from then on.
	"""
	early = local.replace(tzinfo=zone, fold=0).astimezone(UTC)
	late = local.replace(tzinfo=zone, fold=1).astimezone(UTC)
	if early == late:
		return early
	low, high = min(early, late), max(early, late)
	if low.astimezone(zone).replace(tzinfo=None) == local:
		return low
	# The wall time is skipped. The offset changes once between `low` and `high`.
	before = low.astimezone(zone).utcoffset()
	while high - low > timedelta(seconds=1):
		middle = low + (high - low) / 2
		if middle.astimezone(zone).utcoffset() == before:
			low = middle
		else:
			high = middle
	return high.replace(microsecond=0)


@dataclass(frozen=True)
class QuietHoursRule:
	"""One country's quiet hours as local wall times."""

	start: time
	end: time

	def __post_init__(self):
		if self.start == self.end:
			raise ValueError("Quiet hours need different start and end times.")

	def contains(self, wall: time) -> bool:
		if self.start < self.end:
			return self.start <= wall < self.end
		return wall >= self.start or wall < self.end

	def first_allowed(self, moment: datetime, zone: ZoneInfo) -> datetime:
		"""First UTC instant after the quiet hours that hold `moment`."""
		local = moment.astimezone(zone)
		wall = local.time().replace(tzinfo=None)
		end_day: date = local.date()
		if self.start > self.end and wall >= self.start:
			end_day += timedelta(days=1)
		return _first_instant_of_wall_time(datetime.combine(end_day, self.end), zone)

	def to_dict(self) -> dict[str, str]:
		return {"start": self.start.strftime("%H:%M"), "end": self.end.strftime("%H:%M")}


def parse_rules(raw: Mapping) -> dict[str, QuietHoursRule]:
	"""Rules by ISO 3166-1 alpha-2 country code. A bad entry raises ValueError."""
	countries = raw.get("countries") if isinstance(raw, Mapping) else None
	if not isinstance(countries, Mapping):
		raise ValueError("The quiet hours file needs a `countries` object.")
	rules: dict[str, QuietHoursRule] = {}
	for country, entry in countries.items():
		if not isinstance(country, str) or _COUNTRY.fullmatch(country) is None:
			raise ValueError(f"Country must be a two letter code: {country!r}")
		if not isinstance(entry, Mapping):
			raise ValueError(f"Quiet hours of {country} must be an object.")
		rules[country.upper()] = QuietHoursRule(_wall_time(entry.get("start")), _wall_time(entry.get("end")))
	return rules


def load_rules(path: Path) -> dict[str, QuietHoursRule]:
	return parse_rules(json.loads(Path(path).read_text(encoding="utf-8")))


def _zone_or_none(name) -> ZoneInfo | None:
	if not isinstance(name, str) or not name.strip():
		return None
	try:
		return ZoneInfo(name.strip())
	except (ZoneInfoNotFoundError, ValueError, OSError):
		return None


@dataclass(frozen=True)
class QuietHoursRefusal:
	"""Why a commercial send was refused and when the caller may retry."""

	retry_at: datetime
	time_zone: str
	country: str
	rule: QuietHoursRule

	def to_dict(self) -> dict[str, str]:
		return {
			"reason": QUIET_HOURS_REASON,
			"retry_at": _utc_text(self.retry_at),
			"time_zone": self.time_zone,
			"country": self.country,
			"quiet_start": self.rule.to_dict()["start"],
			"quiet_end": self.rule.to_dict()["end"],
		}


class RecipientSettings:
	"""Read the recipient's time zone and country, with the tenant's values as fallback."""

	def time_zone(self, recipient: str) -> ZoneInfo:
		own = _zone_or_none(frappe.db.get_value("User", recipient, "time_zone"))
		if own is not None:
			return own
		return _zone_or_none(frappe.utils.get_system_timezone()) or ZoneInfo("UTC")

	def country(self, recipient: str) -> str | None:
		for raw in (
			frappe.db.get_default("country", recipient),
			frappe.db.get_single_value("System Settings", "country"),
		):
			if code := self._code(raw):
				return code
		return None

	@staticmethod
	def _code(raw) -> str | None:
		if not isinstance(raw, str) or not raw.strip():
			return None
		cleaned = raw.strip()
		if _COUNTRY.fullmatch(cleaned):
			return cleaned.upper()
		code = frappe.db.get_value("Country", cleaned, "code")
		return code.strip().upper() if isinstance(code, str) and _COUNTRY.fullmatch(code.strip()) else None


class QuietHoursGuard:
	"""Decide whether a commercial message may go to a recipient now."""

	def __init__(
		self,
		*,
		rules_loader: Callable[[], Mapping[str, QuietHoursRule]] | None = None,
		recipient_settings: RecipientSettings | None = None,
		clock: Callable[[], datetime] | None = None,
	):
		self._rules_loader = rules_loader
		self._settings = recipient_settings or RecipientSettings()
		self._clock = clock

	def check(self, recipient: str) -> QuietHoursRefusal | None:
		"""None when the send is allowed now, else the refusal with the first allowed instant."""
		country = self._settings.country(recipient)
		rules = self._rules_loader() if self._rules_loader else load_rules(RULES_FILE)
		rule = rules.get(country) if country else None
		if rule is None:
			return None
		zone = self._settings.time_zone(recipient)
		now = (self._clock or utc_now)()
		if now.utcoffset() is None:
			raise ValueError("The clock must give an aware datetime.")
		if not rule.contains(now.astimezone(zone).time().replace(tzinfo=None)):
			return None
		return QuietHoursRefusal(rule.first_allowed(now, zone), zone.key, country, rule)
