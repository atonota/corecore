# SPDX-License-Identifier: AGPL-3.0
"""Keep the core in charge of people while Suite runs beside it.

Suite expects to own the site: it gives every new person its own role, and it prepares a person only
while the user record is created. In the core an administrator decides who gets the products, and most
people were there before Suite came.
"""

import frappe

ROLE = "Suite User"
RESERVED = ("Guest", "Administrator")


def before_user_insert(doc, method: str | None = None) -> None:
	"""Stop Suite from giving its role to every new person.

	A new record says "System User" until Frappe works out the type from the roles. Suite reads that
	early value, adds a role with Desk access, and a portal member becomes a Desk user. Runs before
	Suite's hook. Frappe sets the right type later from the roles that the caller asked for.
	"""
	if doc.name not in RESERVED and doc.user_type == "System User":
		doc.user_type = "Website User"


def before_user_save(doc, method: str | None = None) -> None:
	"""Let an administrator disable or enable a person who was here before Suite.

	Suite refuses the change when the person has no file space. Runs before Suite's hook.
	"""
	if doc.flags.in_insert or doc.name in RESERVED or not doc.has_value_changed("enabled"):
		return
	if _needs_file_space(doc.name):
		from suite.drive.install import after_user_insert

		after_user_insert(doc)


def on_user_update(doc, method: str | None = None) -> None:
	"""Prepare a person when an administrator gives them the Suite role."""
	if doc.flags.in_insert or doc.name in RESERVED or not doc.enabled:
		return
	if ROLE not in {row.role for row in doc.get("roles") or []} or not _needs_file_space(doc.name):
		return
	from suite.composition.users import after_insert

	after_insert(doc)


def _needs_file_space(user: str) -> bool:
	if "suite" not in frappe.get_installed_apps() or frappe.db.exists("Drive Root", {"user": user}):
		return False
	from suite.utils.user import is_suite_guest

	return not is_suite_guest(user)
