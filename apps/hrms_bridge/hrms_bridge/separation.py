# SPDX-License-Identifier: MIT
"""CC-P673: an approved HRMS separation asks idpass to end one organisation membership.

idpass owns membership and Frappe never writes it, so requests are derived on read and not stored.
Only a submitted separation whose `boarding_begins_on` has arrived asks, and only for the membership
of the site's own organisation. The status follows the record `identity-sync` derives from idpass.
"""

from collections.abc import Callable, Iterable, Mapping
from datetime import date

from platform_core.sdk import Module

SEPARATION_DOCTYPE = "Employee Separation"
SUBMITTED = 1
REQUESTED = "requested"
COMPLETED = "completed"
MANAGER_ROLE = "System Manager"


class SeparationRevocations:
	"""List revocation requests of one site. Every site fact comes through the constructor."""

	def __init__(
		self,
		organization: Callable[[], str],
		separations: Callable[[date], Iterable[Mapping]],
		employee_user: Callable[[str], str | None],
		membership: Callable[[str, str], tuple[str, bool] | None],
		today: Callable[[], date],
	) -> None:
		self._organization = organization
		self._separations = separations
		self._employee_user = employee_user
		self._membership = membership
		self._today = today

	def requests(self) -> dict:
		organization = self._organization()
		listed = []
		if organization:
			today = self._today()
			for row in self._separations(today):
				begins_on = row.get("boarding_begins_on")
				if row.get("docstatus") != SUBMITTED or not isinstance(begins_on, date) or begins_on > today:
					continue
				user = self._employee_user(row.get("employee"))
				found = self._membership(user, organization) if user else None
				if found:
					name, active = found
					status = REQUESTED if active else COMPLETED
					listed.append({"separation": row.get("name"), "organization": organization, "membership": name, "status": status})
		return {"organization": organization, "requests": listed}



def _site_separations(today: date) -> list[dict]:
	import frappe

	# The action is for System Manager only.
	# list-limit: a cut list would hide a revocation request.
	rows = frappe.get_all(
		SEPARATION_DOCTYPE,
		filters={"docstatus": SUBMITTED, "boarding_begins_on": ("<=", today.isoformat())},
		fields=["name", "employee", "boarding_begins_on", "docstatus"],
		order_by="boarding_begins_on asc, name asc",
	)
	return [row if isinstance(row, Mapping) else vars(row) for row in rows]


def _site_membership(user: str, organization: str) -> tuple[str, bool] | None:
	import frappe

	from platform_core.identity import site_membership

	active = site_membership.active_membership(user, organization)
	if active:
		return active, True
	ended = frappe.db.exists(
		site_membership.MEMBERSHIP_DOCTYPE,
		{"user": user, "organization": organization, "status": site_membership.ENDED},
	)
	return (ended, False) if ended else None


def site_revocations() -> SeparationRevocations:
	"""Build the production list from the current site."""
	import frappe
	from frappe.utils import nowdate

	from platform_core.identity import site_membership

	return SeparationRevocations(
		site_membership.site_organization,
		_site_separations,
		lambda employee: frappe.db.get_value("Employee", employee, "user_id") if employee else None,
		_site_membership,
		lambda: date.fromisoformat(nowdate()),
	)


class SeparationModule(Module):
	"""SDK module `hrms_bridge.separation`. Only a System Manager reads the revocation requests."""

	actions = ("separation_revocations",)

	def __init__(self, revocations: SeparationRevocations | None = None) -> None:
		self._revocations = revocations

	def permitted(self, action: str) -> bool:
		import frappe

		user = frappe.session.user
		return isinstance(user, str) and user not in {"", "Guest"} and MANAGER_ROLE in frappe.get_roles(user)

	def separation_revocations(self) -> dict:
		return (self._revocations or site_revocations()).requests()
