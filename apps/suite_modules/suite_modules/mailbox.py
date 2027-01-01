# SPDX-License-Identifier: AGPL-3.0
"""Give an existing person of the core a mailbox. No second person and no password is made."""

import secrets

import frappe
from frappe import _


@frappe.whitelist(methods=["POST"])
def open_mailbox(user: str, address: str) -> dict:
	"""Open `address` for `user` through Suite's own account creation."""
	frappe.only_for("System Manager")
	if not frappe.has_permission("User", "write", doc=user):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	from suite.suite_core.storage import state

	state(lock=True)
	# Keep the existing person present until Suite has finished linking the account.
	person = frappe.db.get_value(
		"User",
		{"name": user, "enabled": 1},
		["name", "first_name", "last_name"],
		as_dict=True,
		for_update=True,
	)
	if not person or user in frappe.STANDARD_USERS or "Suite User" not in frappe.get_roles(user):
		frappe.throw(_("Give this person the Suite User role first."), frappe.ValidationError)
	settings = frappe.db.get_value(
		"User Settings", {"user": user}, ["username", "backup_email"], as_dict=True, for_update=True
	)
	if settings and settings.username:
		frappe.throw(
			_("This person already has the mailbox {0}.").format(settings.username), frappe.ValidationError
		)
	request = frappe.new_doc("Mail Account Request")
	fields = {"account": address, "send_invite": 0, "is_verified": 1}
	# Suite copies the request's recovery address back to User Settings during provisioning.
	if settings and settings.backup_email:
		fields["backup_email"] = settings.backup_email
	request.update(fields)
	request.insert()
	request.check_permission("write")
	# Only Suite's create_account can persist the link. Inserting a linked request is forbidden.
	request.suite_user = person.name
	# Suite asks for a password argument, but uses it only for a new person. This one is thrown away.
	request.create_account(person.first_name, person.last_name, secrets.token_urlsafe(48))
	request.save()
	return {"user": user, "address": request.account}
