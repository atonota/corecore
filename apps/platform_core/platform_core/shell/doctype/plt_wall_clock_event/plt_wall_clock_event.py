# SPDX-License-Identifier: MIT
"""The "Wall Clock Event" record: a future event kept as wall time and IANA zone (CC-P260)."""

from frappe.model.document import Document

from platform_core.wall_clock_events import event_values

# A change to one of these fields gives a new UTC instant. Other edits keep the stored instant.
INSTANT_SOURCES = ("wall_time", "time_zone", "fold")


class PLTWallClockEvent(Document):
	"""The UTC instant always comes from the wall time. A user never writes it by hand."""

	def validate(self) -> None:
		if (
			self.is_new()
			or not self.at_utc
			or any(self.has_value_changed(field) for field in INSTANT_SOURCES)
		):
			self.wall_time, self.at_utc = event_values(self.wall_time, self.time_zone, self.fold)
