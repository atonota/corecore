# SPDX-License-Identifier: MIT
"""CC-P670: Employee Checkin to Attendance through the HRMS Auto Attendance of a Shift Type.

HRMS computes the Attendance. `Shift Type.process_auto_attendance` groups the unlinked check-ins of
one shift start and calls `mark_attendance_and_link_log` (hrms/hr/doctype/shift_type/shift_type.py,
version-16). This module adds only two proven differences:

- A repeated delivery of the same check-in returns the stored log. HRMS `validate_duplicate_log`
  throws on it (employee_checkin.py), so a retrying device would only see an error.
- A shift is processed only when it reads IN and OUT strictly from the log type. In the alternating
  mode `calculate_working_hours` takes the last log as OUT, so a missing check-out would become
  estimated working time.

It uses only public Frappe APIs and the whitelisted HRMS document method. It reads no HRMS table.
"""

from platform_core.sdk import Module

STRICT_LOG_TYPE = "Strictly based on Log Type in Employee Checkin"
LOG_TYPES = ("IN", "OUT")


class AttendanceModule(Module):
	"""SDK module `hrms_bridge.attendance`. Frappe checks the user's permission on every record."""

	actions = ("record_checkin", "mark_shift_attendance")

	def permitted(self, action: str) -> bool:
		import frappe

		user = frappe.session.user
		return isinstance(user, str) and bool(user) and user != "Guest"

	def record_checkin(self, employee: str, time: str, log_type: str, device_id: str | None = None) -> dict:
		"""Store one Employee Checkin once. A repeated delivery returns the stored log."""
		import frappe

		if log_type not in LOG_TYPES:
			frappe.throw(frappe._("The check-in log type must be IN or OUT."), frappe.ValidationError)
		filters = {"employee": employee, "time": time, "log_type": log_type}
		stored = frappe.get_list("Employee Checkin", filters=filters, pluck="name", limit=1)
		if stored:
			return {"name": stored[0], "duplicate": True}
		values = {"doctype": "Employee Checkin", **filters, "device_id": device_id}
		return {"name": frappe.get_doc(values).insert().name, "duplicate": False}

	def mark_shift_attendance(self, shift_type: str) -> dict:
		"""Let HRMS mark the Attendance of one Shift Type from its unlinked check-ins."""
		import frappe

		shift = frappe.get_doc("Shift Type", shift_type)
		shift.check_permission("write")
		if shift.determine_check_in_and_check_out != STRICT_LOG_TYPE:
			frappe.throw(
				frappe._("Shift Type {0} must read IN and OUT strictly from the log type.").format(shift_type),
				frappe.ValidationError,
			)
		if not shift.enable_auto_attendance:
			frappe.throw(frappe._("Auto Attendance is off for Shift Type {0}.").format(shift_type), frappe.ValidationError)
		shift.process_auto_attendance()
		return {"shift_type": shift_type, "processed": True}
