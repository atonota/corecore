# SPDX-License-Identifier: MIT
"""The "PLT Work Calendar" record: business days of one country in one year (CC-P261)."""

import frappe
from frappe import _
from frappe.model.document import Document

from platform_core.sdk import work_calendar


class PLTWorkCalendar(Document):
	def validate(self):
		"""Apply the same rules as the import, so a hand-edited record stays usable by the SDK."""
		try:
			work_calendar.validate(work_calendar.from_record(self, self.get("exceptions") or ()))
		except work_calendar.WorkCalendarError as error:
			frappe.throw(_(str(error)), title=_("Invalid work calendar"))
