"""Allow independent hour slots for a Press release group."""

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def validate_groups(rows):
	seen = set()
	for row in rows:
		if not 0 <= row.hour <= 23:
			raise ValueError(f"Row {row.idx}: Hour must be between 0 and 23")
		if not any(row.get(day) for day in WEEKDAYS):
			raise ValueError(f"Row {row.idx}: Select at least one day for {row.release_group}")
		slot = (row.release_group, row.hour)
		if slot in seen:
			raise ValueError(f"Row {row.idx}: {row.release_group} already has a schedule at hour {row.hour}")
		seen.add(slot)


class ScheduledDeploySettingsPolicy:
	def validate(self):
		# The Press controller would reject any second row for the group.
		import frappe

		try:
			validate_groups(self.groups)
		except ValueError as error:
			frappe.throw(str(error))
