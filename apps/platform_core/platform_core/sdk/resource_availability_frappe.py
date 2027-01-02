# SPDX-License-Identifier: MIT
"""Frappe adapter for `platform_core.sdk.resource_availability` (CC-P694).

A resource is busy during each open Event whose `reference_doctype` and `reference_docname` name it.
The adapter uses the ready `frappe.desk.doctype.event.event.get_events` of Frappe 16.68.0 (event.py
line 370). That function returns only Open events, expands repeating events and hides private
events the session user may not see. It checks no DocType permission, so the adapter first checks
read permission on Event and on the resource. Each tenant site reads only its own database.
"""

from datetime import datetime, time, timedelta

from platform_core.sdk.resource_availability import Decision, ResourceLimit, TimeRange, check_availability

GET_EVENTS = "frappe.desk.doctype.event.event.get_events"


def _busy_range(event) -> TimeRange:
	if event.all_day or not event.ends_on:
		last_day = (event.ends_on or event.starts_on).date()
		return TimeRange(datetime.combine(event.starts_on.date(), time()),
			datetime.combine(last_day + timedelta(days=1), time()))
	return TimeRange(event.starts_on, event.ends_on)


class EventBusyTimes:
	"""`BusyTimes` port filled from the Frappe Event calendar of the current site."""

	def __init__(self, frappe):
		self.frappe = frappe

	def busy(self, resource: tuple[str, str], window: TimeRange) -> list[TimeRange]:
		doctype, name = resource
		self.frappe.has_permission("Event", "read", throw=True)
		self.frappe.has_permission(doctype, "read", doc=name, throw=True)
		get_events = self.frappe.get_attr(GET_EVENTS)
		events = get_events(window.start.date(), window.end.date(),
			filters={"reference_doctype": doctype, "reference_docname": name})
		return [_busy_range(event) for event in events]


def resource_decision(resource_doctype: str, resource_name: str, start: datetime, end: datetime,
		limit: ResourceLimit, *, frappe=None) -> Decision:
	"""Decide for the current site whether the resource is free between `start` and `end`."""
	if frappe is None:
		import frappe
	return check_availability((resource_doctype, resource_name), TimeRange(start, end), limit,
		busy_times=EventBusyTimes(frappe), clock=frappe.utils.now_datetime)
