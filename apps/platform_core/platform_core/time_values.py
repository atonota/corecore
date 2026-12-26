"""Calendar days and instants as separate types (AJA-1769, `docs/contracts.md`).

- A calendar day is a date without a time. It never shifts with the time zone.
- A closing instant is one point in time. It is stored in UTC and shown in the reader's time zone.
- A local wall time inside the repeated hour of a daylight saving change needs an explicit `fold`.
  A local wall time inside the skipped hour is rejected.
- A TZDB source gives the rules of a time zone and the TZDB release that holds them (CC-P260).
  `SystemTzdb` reads the same files as `zoneinfo`. Tests pass their own source.

The module uses only the standard library, so the API layer and notifications share it.
"""

from __future__ import annotations

import re
import zoneinfo
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timezone, tzinfo
from importlib import import_module
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_CALENDAR_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# Same pattern as the `Instant` schema in `contracts/platform_core-shell.openapi.yaml`.
_INSTANT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-5][0-9])")
# A TZDB release name, such as 2026f. A suffix such as "-rearguard" names a file format, not a release.
_TZDB_RELEASE = re.compile(r"([0-9]{4}[a-z]+)")
# Python keeps microseconds. More digits would be cut without a warning, so they are rejected.
_MAX_FRACTION_DIGITS = 6


class AmbiguousLocalTimeError(ValueError):
	"""The local wall time happens twice in this time zone. The caller must pass `fold`."""


class NonexistentLocalTimeError(ValueError):
	"""The local wall time does not happen in this time zone. The clocks skip it."""


def _convert(moment: datetime, zone: tzinfo) -> datetime:
	"""Move `moment` to `zone`. A result outside the years 1 to 9999 raises ValueError."""
	try:
		return moment.astimezone(zone)
	except OverflowError as error:
		raise ValueError(f"{moment.isoformat()} is outside the supported years.") from error


def _zone(name: str, fresh: bool = False) -> ZoneInfo:
	try:
		return ZoneInfo.no_cache(name) if fresh else ZoneInfo(name)
	except (ZoneInfoNotFoundError, ValueError, TypeError) as error:
		raise ValueError(f"Unknown time zone: {name!r}") from error


@dataclass(frozen=True)
class CalendarDay:
	"""A date without a time and without a time zone."""

	day: date

	def __post_init__(self):
		if type(self.day) is not date:
			raise TypeError("CalendarDay takes a date, not a datetime.")

	@classmethod
	def parse(cls, raw: str) -> CalendarDay:
		if not isinstance(raw, str) or _CALENDAR_DAY.fullmatch(raw) is None:
			raise ValueError(f"Calendar day must be YYYY-MM-DD: {raw!r}")
		return cls(date.fromisoformat(raw))

	def in_time_zone(self, time_zone: str) -> date:
		"""The same day in every time zone. The zone is checked but not applied."""
		_zone(time_zone)
		return self.day

	def to_api(self) -> str:
		return self.day.isoformat()


def closing_instant(local: datetime, time_zone: str, fold: int | None = None) -> datetime:
	"""Turn a closing time into one UTC instant.

	A `local` with a `datetime.timezone` keeps its instant. A naive `local` is read as wall time
	in `time_zone`. A `local` with a ZoneInfo is also wall time. Its zone must be `time_zone`.
	Other tzinfo classes are rejected.
	"""
	if not isinstance(local, datetime):
		raise ValueError(f"Closing time must be a datetime: {local!r}")
	if fold is not None and (type(fold) is not int or fold not in (0, 1)):
		raise ValueError(f"fold must be 0 or 1: {fold!r}")
	zone = _zone(time_zone)
	if isinstance(local.tzinfo, ZoneInfo):
		# A ZoneInfo value is a wall time. Python would pick its offset from `fold` without a check.
		if local.tzinfo.key != zone.key:
			raise ValueError(f"{local.isoformat()} is in {local.tzinfo.key}, not in {time_zone}.")
		local = local.replace(tzinfo=None)
	elif isinstance(local.tzinfo, timezone):
		return _convert(local, UTC)
	elif local.tzinfo is not None:
		# Other tzinfo classes may hide daylight saving rules. Their rules cannot be checked here.
		raise ValueError(f"Use datetime.timezone or ZoneInfo, not {type(local.tzinfo).__name__}.")
	return _wall_to_utc(local, zone, time_zone, fold, strict=True)


def wall_time_instant(
	local: datetime, zone: tzinfo, time_zone: str, fold: int | None = None, *, strict: bool
) -> datetime:
	"""The UTC instant of the naive wall time `local` under the rules of `zone` (CC-P260).

	With `strict`, a skipped wall time is rejected and a repeated one needs `fold`, as in
	`closing_instant`. Without `strict`, a repeated wall time takes `fold` or the first instant, and a
	skipped wall time takes the offset before the change, so 01:30 becomes 02:30 summer time. The
	lenient form is for instants that are calculated again later, such as a weekly occurrence.
	"""
	if not isinstance(local, datetime) or local.tzinfo is not None:
		raise ValueError(f"Wall time must be a datetime without a time zone: {local!r}")
	if fold is not None and (type(fold) is not int or fold not in (0, 1)):
		raise ValueError(f"fold must be 0 or 1: {fold!r}")
	return _wall_to_utc(local, zone, time_zone, fold, strict=strict)


def _wall_to_utc(
	local: datetime, zone: tzinfo, time_zone: str, fold: int | None, *, strict: bool
) -> datetime:
	early = local.replace(tzinfo=zone, fold=0)
	late = local.replace(tzinfo=zone, fold=1)
	if early.utcoffset() == late.utcoffset():
		return _convert(early, UTC)
	round_trip = _convert(_convert(early, UTC), zone).replace(tzinfo=None)
	if round_trip != local:
		if strict:
			raise NonexistentLocalTimeError(f"{local.isoformat()} does not exist in {time_zone}.")
		return _convert(early, UTC)
	if fold is None:
		if strict:
			raise AmbiguousLocalTimeError(
				f"{local.isoformat()} happens twice in {time_zone}. Pass fold=0 or fold=1."
			)
		fold = 0
	return _convert(late if fold == 1 else early, UTC)


class TzdbSource(Protocol):
	"""Rules of the IANA time zone database (TZDB) and the name of their release."""

	def version(self) -> str | None:
		"""Release name, such as 2026f, or None when the release is unknown."""

	def zone(self, name: str) -> tzinfo:
		"""Rules of one IANA time zone. An unknown name raises ValueError."""


_FROM_PACKAGE = object()


class SystemTzdb:
	"""The TZDB that `zoneinfo` reads on this server.

	`zoneinfo` looks in the folders of `zoneinfo.TZPATH` first and then in the `tzdata` package. The
	release name is read in the same order: the `+VERSION` file, then the first line of `tzdata.zi`,
	then `tzdata.IANA_VERSION`.
	"""

	def __init__(self, tzpath: Sequence[str] | None = None, tzdata_version=_FROM_PACKAGE) -> None:
		self._tzpath = tuple(zoneinfo.TZPATH if tzpath is None else tzpath)
		self._tzdata_version = tzdata_version
		self._zones: dict[str, ZoneInfo] = {}

	def version(self) -> str | None:
		for folder in self._tzpath:
			for file_name, prefix in (("+VERSION", ""), ("tzdata.zi", "# version ")):
				try:
					first_line = (Path(folder) / file_name).read_text(encoding="ascii").splitlines()[0]
				except (OSError, UnicodeDecodeError, IndexError):
					continue
				if first_line.startswith(prefix) and (release := _release(first_line[len(prefix):])):
					return release
		return _release(_package_version() if self._tzdata_version is _FROM_PACKAGE else self._tzdata_version)

	def zone(self, name: str) -> tzinfo:
		"""Rules read from the files now, not the copy `ZoneInfo` keeps from an older release.

		A long-running worker keeps `ZoneInfo` objects in a cache. After a tzdata update the cache
		would still hold the old rules while `version()` already names the new release. One source
		object reads each zone once, so build a new source for each run.
		"""
		if name not in self._zones:
			self._zones[name] = _zone(name, fresh=True)
		return self._zones[name]


def _package_version() -> str | None:
	try:
		return getattr(import_module("tzdata"), "IANA_VERSION", None)
	except ImportError:
		return None


def _release(raw: object) -> str | None:
	match = _TZDB_RELEASE.match(raw.strip()) if isinstance(raw, str) else None
	return match.group(1) if match else None


def default_tzdb() -> TzdbSource:
	"""The TZDB source of the server."""
	return SystemTzdb()


def parse_instant(raw: str) -> datetime:
	"""Read an instant in the contract form, such as 2026-11-27T09:30:00+03:00. The offset is required."""
	if not isinstance(raw, str):
		raise ValueError(f"Instant must be text: {raw!r}")
	match = _INSTANT.fullmatch(raw)
	if match is None:
		raise ValueError(f"Instant must be YYYY-MM-DDTHH:MM:SS with Z or +HH:MM: {raw!r}")
	fraction = match.group(1)
	if fraction is not None and len(fraction) - 1 > _MAX_FRACTION_DIGITS:
		raise ValueError(f"Instant allows at most {_MAX_FRACTION_DIGITS} fraction digits: {raw!r}")
	return _convert(datetime.fromisoformat(raw), UTC)


def _require_utc(instant: datetime) -> datetime:
	if not isinstance(instant, datetime) or instant.utcoffset() is None:
		raise ValueError(f"Stored instant must be an aware datetime: {instant!r}")
	return _convert(instant, UTC)


def instant_payload(instant: datetime | str, time_zone: str) -> dict[str, str]:
	"""One stored instant and its wall time in `time_zone` (CC-157).

	The stored instant is always UTC. Only the shown local value follows the time zone, so a
	reader who moves to another zone sees another wall time for the same instant. Text input must
	be in the contract form with an offset, such as 2027-01-01T22:30:00Z.
	"""
	stored = parse_instant(instant) if isinstance(instant, str) else _require_utc(instant)
	local = _convert(stored, _zone(time_zone))
	if local.utcoffset().seconds % 60:
		# Old local mean time offsets carry seconds, such as +01:56:56. The `Instant` schema has none.
		raise ValueError(f"{time_zone} offset on {local.date()} has seconds and cannot be shown as an Instant.")
	return {"at": stored.isoformat(), "time_zone": time_zone, "at_local": local.isoformat()}


def closing_payload(instant: datetime, time_zone: str) -> dict[str, str]:
	"""The API fields for one closing instant."""
	payload = instant_payload(_require_utc(instant), time_zone)
	return {
		"closes_at": payload["at"],
		"time_zone": payload["time_zone"],
		"closes_at_local": payload["at_local"],
	}


def closing_notice(instant: datetime, time_zone: str) -> str:
	"""Notification text. It carries the same local value and offset as the API response."""
	payload = closing_payload(instant, time_zone)
	return f"Closes at {payload['closes_at_local']} ({payload['time_zone']})."
