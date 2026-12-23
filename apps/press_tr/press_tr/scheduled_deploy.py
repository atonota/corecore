# SPDX-License-Identifier: AGPL-3.0
"""Allow independent hour slots for a Press release group."""

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _english(message, context=None):
	return message


def validate_groups(rows, translate=_english):
	seen = set()
	for row in rows:
		if not 0 <= row.hour <= 23:
			raise ValueError(
				translate("Row {0}: Hour must be between 0 and 23", context="press_tr").format(row.idx)
			)
		if not any(row.get(day) for day in WEEKDAYS):
			raise ValueError(
				translate("Row {0}: Select at least one day for {1}", context="press_tr").format(
					row.idx, row.release_group
				)
			)
		slot = (row.release_group, row.hour)
		if slot in seen:
			raise ValueError(
				translate("Row {0}: {1} already has a schedule at hour {2}", context="press_tr").format(
					row.idx, row.release_group, row.hour
				)
			)
		seen.add(slot)


class ScheduledDeploySettingsPolicy:
	def validate(self):
		# The Press controller would reject any second row for the group.
		import frappe

		try:
			validate_groups(self.groups, translate=frappe._)
		except ValueError as error:
			frappe.throw(str(error))
