# SPDX-License-Identifier: MIT
"""Recalculate future wall-time events after a TZDB rule change (CC-P260).

A `PLT Wall Clock Event` row keeps the wall time, the IANA zone name and the UTC instant calculated
from them. A new TZDB release can move the offset of a zone. Then the stored UTC instant no longer
matches the wall time. `WallClockRecalculator` calculates every future event again:

- In preview mode it lists the events whose UTC instant would change. It writes nothing.
- In apply mode it writes the new UTC instant of those events only. Wall time and zone stay.

An administrator starts it by hand: `bench --site <site> recalculate-wall-clock-events` or the HTTP
endpoint `platform_core.api.wall_clock.recalculate_wall_clock_events`. No scheduled job runs it.
"""

import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Protocol

import frappe

from platform_core.sdk.wall_clock import WallClockEvent
from platform_core.time_values import TzdbSource, default_tzdb, parse_instant

EVENT_DOCTYPE = "PLT Wall Clock Event"
EVENT_FIELDS = ("name", "wall_time", "time_zone", "at_utc", "fold", "repeat")
# Select values of the DocType and the repeat rules of the SDK model.
REPEAT_RULES = {"": None, "Weekly": "weekly"}
ADMIN_ROLE = "System Manager"
WALL_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}")


def utc_now() -> datetime:
	return datetime.now(UTC)


class WallClockEventStore(Protocol):
	def future_events(self, now: datetime) -> Iterable[tuple[str, dict]]:
		"""Stored rows whose UTC instant is at or after `now`, with their names."""

	def save_instant(self, name: str, expected: dict, at: datetime) -> bool:
		"""Write only the UTC instant of one event if the row still equals `expected`."""


class SiteWallClockEventStore:
	"""`PLT Wall Clock Event` rows of the current site.

	Both times are text fields. The desk converts Datetime fields between the site and the user time
	zone, so a Datetime field would change the wall time the user typed. `wall_time` has the form
	2027-10-25T09:00:00. `at_utc` has the form 2027-10-25T08:00:00+00:00, so text order is time order.
	"""

	def future_events(self, now: datetime) -> list[tuple[str, dict]]:
		# list-limit: every future event must be checked. A partial run would leave stale instants.
		rows = frappe.get_all(
			EVENT_DOCTYPE,
			filters={"at_utc": (">=", utc_text(now))},
			fields=list(EVENT_FIELDS),
			order_by="at_utc asc",
			limit_page_length=0,
		)
		return [(row["name"], row) for row in rows]

	def save_instant(self, name: str, expected: dict, at: datetime) -> bool:
		# The row lock keeps a user's edit and this write apart. An edited row is not overwritten.
		current = frappe.db.get_value(EVENT_DOCTYPE, name, list(EVENT_FIELDS), as_dict=True, for_update=True)
		if not current or any(current.get(field) != expected.get(field) for field in EVENT_FIELDS):
			return False
		frappe.db.set_value(EVENT_DOCTYPE, name, "at_utc", utc_text(at), update_modified=False)
		return True


def event_from_row(row: dict) -> WallClockEvent:
	"""The SDK model of one stored row. A malformed row raises ValueError."""
	repeat = row.get("repeat") or ""
	if repeat not in REPEAT_RULES:
		raise ValueError(f"Unknown repeat rule: {repeat!r}")
	fold = row.get("fold")
	return WallClockEvent(
		wall_time=wall_time_value(row.get("wall_time")),
		time_zone=row.get("time_zone"),
		at=parse_instant(row.get("at_utc")),
		fold=None if fold in (None, "") else int(fold),
		repeat=REPEAT_RULES[repeat],
	)


def event_values(wall_time, time_zone, fold=None) -> tuple[str, str]:
	"""Stored wall time and UTC instant of a new or edited event, under the server TZDB.

	A skipped wall time is refused. A repeated wall time needs the "Repeated Hour" value.
	"""
	try:
		fold_value = None if fold in (None, "") else int(fold)
		event = WallClockEvent.schedule(
			wall_time_value(wall_time), time_zone, fold=fold_value, tzdb=default_tzdb()
		)
	except (TypeError, ValueError, LookupError) as error:
		frappe.throw(
			frappe._(
				"Choose a wall time that happens once in {0}: {1}", context="platform_core.wall_clock"
			).format(time_zone, error),
			frappe.ValidationError,
		)
	return event.wall_time.isoformat(), utc_text(event.at)


class WallClockRecalculator:
	"""Calculate the UTC instant of every future event again from its wall time."""

	def __init__(
		self,
		store: WallClockEventStore,
		tzdb: TzdbSource,
		clock: Callable[[], datetime] = utc_now,
	) -> None:
		self._store = store
		self._tzdb = tzdb
		self._clock = clock

	def run(self, apply: bool = False) -> dict:
		changes, skipped = [], []
		for name, row in self._store.future_events(self._clock()):
			try:
				stored = event_from_row(row)
				fresh = stored.recalculated(self._tzdb)
			except (TypeError, ValueError, LookupError) as error:
				skipped.append({"event": name, "reason": str(error)})
				continue
			if fresh.at == stored.at:
				continue
			if apply and not self._store.save_instant(name, row, fresh.at):
				skipped.append({"event": name, "reason": "The event changed during the recalculation."})
				continue
			changes.append(
				{
					"event": name,
					"time_zone": stored.time_zone,
					"wall_time": stored.wall_time.isoformat(),
					"previous_at": stored.at.isoformat(),
					"at": fresh.at.isoformat(),
				}
			)
		return {
			"mode": "apply" if apply else "preview",
			"tzdb_version": self._tzdb.version(),
			"changes": changes,
			"skipped": skipped,
			"written": len(changes) if apply else 0,
		}


def recalculate_site_events(apply: bool = False) -> dict:
	"""Run the recalculation on the current site with the server TZDB. The caller checks access."""
	return WallClockRecalculator(SiteWallClockEventStore(), default_tzdb(), utc_now).run(apply)


def recalculate(apply=False) -> dict:
	"""HTTP form: System Manager only. `apply` must be clearly true or false."""
	frappe.only_for(ADMIN_ROLE)
	return recalculate_site_events(parse_mode(apply))


def parse_mode(apply) -> bool:
	if isinstance(apply, bool):
		return apply
	if type(apply) is int and apply in (0, 1):
		return bool(apply)
	if isinstance(apply, str) and apply.strip().lower() in {"0", "1", "false", "true"}:
		return apply.strip().lower() in {"1", "true"}
	frappe.throw(
		frappe._("Pass apply as 0 for a preview or 1 to write.", context="platform_core.wall_clock"),
		frappe.ValidationError,
	)


def wall_time_value(raw) -> datetime:
	"""A wall time as a naive datetime. Text must have the form 2027-10-25T09:00:00."""
	if isinstance(raw, str):
		if WALL_TIME.fullmatch(raw) is None:
			raise ValueError(f"Wall time must be YYYY-MM-DDTHH:MM:SS: {raw!r}")
		raw = datetime.fromisoformat(raw)
	if not isinstance(raw, datetime) or raw.tzinfo is not None:
		raise ValueError(f"Wall time must be a date and time without a time zone: {raw!r}")
	return raw.replace(microsecond=0)


def utc_text(moment: datetime) -> str:
	"""Stored form of a UTC instant, such as 2027-10-25T08:00:00+00:00."""
	return moment.astimezone(UTC).replace(microsecond=0).isoformat()
