# SPDX-License-Identifier: MIT
"""CC-P694: a pure domain service decides if a resource is free for a time range (HYB-DDD09).

The service gets the range, the resource limit, the busy ranges and the current time as input.
The use case reads the busy ranges from a port and the time from a clock. The Frappe adapter fills
the port with the ready `frappe.desk.doctype.event.event.get_events` of Frappe 16.68.0. The stand-in
below copies what that function returns: only Open events, repeats already expanded, filtered on
the fields of the Event row. Two tenant sites hold the same resource name with different events.
"""

import ast
import itertools
import unittest
from datetime import datetime, time
from pathlib import Path
from types import SimpleNamespace as Obj

from platform_core.sdk import resource_availability as service
from platform_core.sdk import resource_availability_frappe as adapter
from platform_core.sdk.resource_availability import Decision, ResourceLimit, TimeRange

ROOM = ("Meeting Room", "Blue Room")
NOW = datetime(2027, 3, 1, 8, 0)


def at(hour, minute=0, day=1):
	return datetime(2027, 3, day, hour, minute)


class FakeBusyTimes:
	def __init__(self, busy):
		self.busy_ranges, self.calls = busy, []

	def busy(self, resource, window):
		self.calls.append((resource, window))
		return list(self.busy_ranges)


class PermissionError_(Exception):
	pass


class Site:
	"""One tenant site as the adapter sees it through the `frappe` module."""

	def __init__(self, events, readable):
		self.events, self.readable, self.event_calls = events, readable, []
		self.PermissionError = PermissionError_
		self.utils = Obj(now_datetime=lambda: NOW)

	def has_permission(self, doctype=None, ptype="read", doc=None, user=None, throw=False):
		if (doctype, doc) in self.readable or (doctype, None) in self.readable:
			return True
		if throw:
			raise PermissionError_(doctype)
		return False

	def get_attr(self, path):
		if path != "frappe.desk.doctype.event.event.get_events":
			raise AttributeError(path)
		return self.get_events

	def get_events(self, start, end, user=None, for_reminder=False, filters=None):
		self.event_calls.append((start, end, filters))
		return [
			Obj(**event) for event in self.events
			if event["status"] == "Open" and all(event.get(field) == wanted for field, wanted in filters.items())
			and start <= event["starts_on"].date() <= end
		]


def event(resource, starts_on, ends_on, status="Open", all_day=0):
	return {"reference_doctype": resource[0], "reference_docname": resource[1], "starts_on": starts_on,
		"ends_on": ends_on, "status": status, "all_day": all_day}


class ResourceAvailabilityDecision(unittest.TestCase):
	def test_same_inputs_give_same_decision_and_reason(self):
		limit = ResourceLimit(capacity=2, min_minutes=30, max_minutes=240, opens=time(8), closes=time(18))
		busy = [TimeRange(at(9), at(11)), TimeRange(at(10), at(12)), TimeRange(at(12), at(13)),
			TimeRange(at(7), at(8))]
		cases = {
			(at(10, 30), at(11, 30)): Decision(False, "capacity_full"),
			(at(12), at(13)): Decision(True, "available"),
			(at(11), at(12, 30)): Decision(True, "available"),
			(at(14), at(14, 10)): Decision(False, "too_short"),
			(at(8), at(13)): Decision(False, "too_long"),
			(at(17), at(19)): Decision(False, "outside_hours"),
			(at(23, 50), at(0, 20, day=2)): Decision(False, "outside_hours"),
			(at(7, 30), at(9)): Decision(False, "starts_in_past"),
			(at(15), at(14)): Decision(False, "invalid_range"),
		}
		for (start, end), expected in cases.items():
			for order in itertools.permutations(busy):
				self.assertEqual(service.decide(TimeRange(start, end), limit, order, NOW), expected, (start, end))
		self.assertEqual(set(service.REASONS), {case.reason for case in cases.values()})

	def test_use_case_supplies_clock_and_busy_times(self):
		port = FakeBusyTimes([TimeRange(at(9), at(10))])
		requested = TimeRange(at(9, 30), at(10, 30))
		self.assertEqual(service.check_availability(ROOM, requested, ResourceLimit(), busy_times=port,
			clock=lambda: NOW), Decision(False, "capacity_full"))
		self.assertEqual(port.calls, [(ROOM, requested)])
		self.assertEqual(service.check_availability(ROOM, requested, ResourceLimit(), busy_times=port,
			clock=lambda: at(9, 45)), Decision(False, "starts_in_past"))

	def test_service_makes_no_sql_frappe_network_or_model_call(self):
		tree = ast.parse(Path(service.__file__).read_text())
		imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
			for alias in node.names}
		imported |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
		self.assertLessEqual(imported, {"collections", "dataclasses", "datetime", "typing"})
		names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
		self.assertFalse(names & {"frappe", "sql", "requests", "socket", "urllib", "model_gateway"})


class FrappeEventAdapter(unittest.TestCase):
	def setUp(self):
		self.tenant_a = Site([event(ROOM, at(9), at(11)), event(ROOM, at(13), at(14), status="Cancelled"),
			event(("Meeting Room", "Red Room"), at(15), at(16)), event(ROOM, at(0, day=2), at(0, day=2), all_day=1)],
			readable={("Event", None), ROOM})
		self.tenant_b = Site([], readable={("Event", None), ROOM})

	def decide(self, site, start, end):
		return adapter.resource_decision(*ROOM, start, end, ResourceLimit(), frappe=site)

	def test_permitted_role_gets_each_tenant_own_decision(self):
		self.assertEqual(self.decide(self.tenant_a, at(10), at(12)), Decision(False, "capacity_full"))
		self.assertEqual(self.decide(self.tenant_b, at(10), at(12)), Decision(True, "available"))
		self.assertEqual(self.decide(self.tenant_a, at(13), at(14)), Decision(True, "available"))
		self.assertEqual(self.decide(self.tenant_a, at(15), at(16)), Decision(True, "available"))
		self.assertEqual(self.decide(self.tenant_a, at(23, day=2), at(23, 30, day=2)),
			Decision(False, "capacity_full"))
		self.assertEqual(self.tenant_a.event_calls[0], (at(10).date(), at(12).date(),
			{"reference_doctype": ROOM[0], "reference_docname": ROOM[1]}))

	def test_role_without_read_permission_is_refused_before_events_are_read(self):
		for readable in ({ROOM}, {("Event", None)}):
			site = Site(self.tenant_a.events, readable=readable)
			with self.assertRaises(PermissionError_):
				self.decide(site, at(10), at(12))
			self.assertEqual(site.event_calls, [])


if __name__ == "__main__":
	unittest.main()
