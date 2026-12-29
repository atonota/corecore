# SPDX-License-Identifier: AGPL-3.0
"""Give an existing person of the core a mailbox. No second person and no password is made."""

import secrets

import frappe
from frappe import _


@frappe.whitelist(methods=["POST"])
def open_mailbox(user: str, address: str) -> dict:
	"""Open `address` for `user` through Suite's own account creation."""
	frappe.only_for("System Manager")
	person = frappe.db.get_value(
		"User", {"name": user, "enabled": 1}, ["name", "first_name", "last_name"], as_dict=True
	)
	if not person or user in frappe.STANDARD_USERS or "Suite User" not in frappe.get_roles(user):
		frappe.throw(_("Give this person the Suite User role first."), frappe.ValidationError)
	from suite.suite_core.storage import state

	state(lock=True)
	if held := frappe.db.get_value("User Settings", {"user": user}, "username"):
		frappe.throw(_("This person already has the mailbox {0}.").format(held), frappe.ValidationError)
	request = frappe.new_doc("Mail Account Request")
	# Suite uses the linked person and does not create one when this field is set.
	request.update({"account": address, "suite_user": user, "send_invite": 0, "is_verified": 1})
	# ignore-permissions: only a System Manager reaches this line, and the core has no Desk role for it.
	request.insert(ignore_permissions=True)
	# Suite asks for a password argument, but uses it only for a new person. This one is thrown away.
	request.create_account(person.first_name, person.last_name, secrets.token_urlsafe(48))
	# ignore-permissions: the same request row, saved with the state of the opened mailbox.
	request.save(ignore_permissions=True)
	return {"user": user, "address": request.account}
