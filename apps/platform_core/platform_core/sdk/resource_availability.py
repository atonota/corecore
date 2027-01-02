# SPDX-License-Identifier: MIT
"""Is a resource free for a time range? One pure business decision (CC-P694).

`decide` takes the requested range, the resource limit, the busy ranges and the current time. It
returns the same `Decision` and reason code for the same inputs, whatever the order of the busy
ranges. It makes no SQL, Frappe, network or model call. `check_availability` is the use case: it
reads the busy ranges from a `BusyTimes` port and the current time from a clock. All datetimes of
one call use the same time base, for example the naive site time of Frappe.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, time
from typing import Protocol

# Reason codes in the order the checks run. The first failing check gives the reason.
REASONS = ("invalid_range", "starts_in_past", "too_short", "too_long", "outside_hours", "capacity_full",
	"available")


@dataclass(frozen=True, slots=True)
class TimeRange:
	"""A half-open range: `start` is inside, `end` is outside."""

	start: datetime
	end: datetime

	def overlaps(self, other: "TimeRange") -> bool:
		return self.start < other.end and other.start < self.end


@dataclass(frozen=True, slots=True)
class ResourceLimit:
	"""How many bookings may overlap, the allowed length in minutes and the daily opening hours."""

	capacity: int = 1
	min_minutes: int = 0
	max_minutes: int | None = None
	opens: time | None = None
	closes: time | None = None

	def __post_init__(self) -> None:
		if type(self.capacity) is not int or self.capacity < 1:
			raise ValueError(f"capacity must be a positive integer: {self.capacity!r}")
		if self.max_minutes is not None and self.max_minutes < self.min_minutes:
			raise ValueError("max_minutes must not be less than min_minutes")
		if (self.opens is None) != (self.closes is None) or (self.opens and self.opens >= self.closes):
			raise ValueError("opens and closes must be given together and opens must be earlier")


@dataclass(frozen=True, slots=True)
class Decision:
	available: bool
	reason: str


class BusyTimes(Protocol):
	def busy(self, resource: tuple[str, str], window: TimeRange) -> Iterable[TimeRange]: ...


def _peak(requested: TimeRange, busy: Iterable[TimeRange]) -> int:
	# An end sorts before a start at the same instant, so back-to-back bookings do not overlap.
	points = sorted(point for one in busy if one.overlaps(requested)
		for point in ((max(one.start, requested.start), 1), (min(one.end, requested.end), -1)))
	peak = running = 0
	for _instant, step in points:
		running += step
		peak = max(peak, running)
	return peak


def _outside_hours(requested: TimeRange, limit: ResourceLimit) -> bool:
	if limit.opens is None:
		return False
	return (requested.start.date() != requested.end.date() or requested.start.time() < limit.opens
		or requested.end.time() > limit.closes)


def decide(requested: TimeRange, limit: ResourceLimit, busy: Iterable[TimeRange], now: datetime) -> Decision:
	"""Return whether the resource is free for `requested` and the reason code from `REASONS`."""
	if requested.end <= requested.start:
		return Decision(False, "invalid_range")
	if requested.start < now:
		return Decision(False, "starts_in_past")
	minutes = (requested.end - requested.start).total_seconds() / 60
	if minutes < limit.min_minutes:
		return Decision(False, "too_short")
	if limit.max_minutes is not None and minutes > limit.max_minutes:
		return Decision(False, "too_long")
	if _outside_hours(requested, limit):
		return Decision(False, "outside_hours")
	if _peak(requested, busy) >= limit.capacity:
		return Decision(False, "capacity_full")
	return Decision(True, "available")


def check_availability(resource: tuple[str, str], requested: TimeRange, limit: ResourceLimit, *,
		busy_times: BusyTimes, clock: Callable[[], datetime]) -> Decision:
	"""Use case: the port gives the busy ranges and the clock gives the time for `decide`."""
	return decide(requested, limit, tuple(busy_times.busy(resource, requested)), clock())
