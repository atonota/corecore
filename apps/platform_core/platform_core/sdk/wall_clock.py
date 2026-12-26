# SPDX-License-Identifier: MIT
"""A future event kept as the wall time the user chose (CC-P260).

A meeting at 09:00 in Europe/London must stay at 09:00 when summer time starts or ends, and when a
new TZDB release changes the rules of the zone. So the event keeps three values:

- `wall_time`: the local date and time the user wrote, without a time zone,
- `time_zone`: the IANA name of the zone, such as Europe/London,
- `at`: the UTC instant calculated from the two values under the current rules.

`at` is only a calculated value. Every later occurrence of a repeating event is calculated again
from its own wall time, never by adding hours to the previous UTC instant. When the rules change,
`recalculated` gives the event with a fresh `at`. The module uses only the standard library.
"""

import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from platform_core.time_values import TzdbSource, default_tzdb, wall_time_instant

# Same pattern as `time_zone` of the `WallClockEvent` schema and of the session locale.
TIME_ZONE = re.compile(r"^(UTC|[A-Za-z_]+(/[A-Za-z0-9_+-]+)+)$")
# Repeat rules of an event. A one-off event has no rule.
REPEATS = {"weekly": timedelta(days=7)}


@dataclass(frozen=True, slots=True)
class WallClockEvent:
	"""One future event as wall time, IANA zone and calculated UTC instant."""

	wall_time: datetime
	time_zone: str
	at: datetime
	fold: int | None = None
	repeat: str | None = None

	def __post_init__(self) -> None:
		if not isinstance(self.wall_time, datetime) or self.wall_time.tzinfo is not None:
			raise ValueError(f"Wall time must be a datetime without a time zone: {self.wall_time!r}")
		if not isinstance(self.time_zone, str) or not TIME_ZONE.match(self.time_zone):
			raise ValueError(f"Time zone must be an IANA name: {self.time_zone!r}")
		if not isinstance(self.at, datetime) or self.at.utcoffset() is None:
			raise ValueError(f"The UTC instant must be an aware datetime: {self.at!r}")
		if self.fold is not None and (type(self.fold) is not int or self.fold not in (0, 1)):
			raise ValueError(f"fold must be 0 or 1: {self.fold!r}")
		if self.repeat is not None and self.repeat not in REPEATS:
			raise ValueError(f"Unknown repeat rule: {self.repeat!r}")
		object.__setattr__(self, "at", self.at.astimezone(UTC))

	@classmethod
	def schedule(
		cls,
		wall_time: datetime,
		time_zone: str,
		*,
		fold: int | None = None,
		repeat: str | None = None,
		tzdb: TzdbSource | None = None,
	) -> "WallClockEvent":
		"""A new event. A skipped wall time is rejected and a repeated one needs `fold`."""
		source = tzdb or default_tzdb()
		at = wall_time_instant(wall_time, source.zone(time_zone), time_zone, fold, strict=True)
		return cls(wall_time, time_zone, at, fold, repeat)

	def recalculated(self, tzdb: TzdbSource | None = None) -> "WallClockEvent":
		"""The same wall time and zone with `at` calculated under the rules of `tzdb`.

		A stored event is never refused. If the new rules skip its wall time, the offset before the
		change is used. If they repeat it, the stored `fold` or the first instant is used.
		"""
		return replace(self, at=self._instant(self.wall_time, self.fold, tzdb))

	def next_occurrence(self, tzdb: TzdbSource | None = None) -> "WallClockEvent":
		"""The next occurrence of a repeating event, calculated from its own wall time."""
		if self.repeat is None:
			raise ValueError("A one-off event has no next occurrence.")
		wall_time = self.wall_time + REPEATS[self.repeat]
		# `fold` chose one of two instants on the first day. It says nothing about a later day.
		return replace(self, wall_time=wall_time, fold=None, at=self._instant(wall_time, None, tzdb))

	def occurrences(self, count: int, tzdb: TzdbSource | None = None) -> list["WallClockEvent"]:
		"""This event and the following occurrences, `count` events in total."""
		if type(count) is not int or count < 1:
			raise ValueError(f"count must be a positive integer: {count!r}")
		events = [self]
		while len(events) < count:
			events.append(events[-1].next_occurrence(tzdb))
		return events

	def to_api(self) -> dict:
		"""The event as the `WallClockEvent` schema of `contracts/platform_core-shell.openapi.yaml`."""
		return {
			"wall_time": self.wall_time.isoformat(),
			"time_zone": self.time_zone,
			"at": self.at.isoformat(),
			"fold": self.fold,
			"repeat": self.repeat,
		}

	def _instant(self, wall_time: datetime, fold: int | None, tzdb: TzdbSource | None) -> datetime:
		source = tzdb or default_tzdb()
		return wall_time_instant(wall_time, source.zone(self.time_zone), self.time_zone, fold, strict=False)
