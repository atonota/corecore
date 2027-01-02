# SPDX-License-Identifier: MIT
"""PARTY-09 (CC-P597): a customer reaches the portal through an IDPass invitation.

- IDPass is the account and membership source. The invitation runs through the identity module's
  `user_admin.invite_user` (identity-sync `/v1/invitations`, preview then approved run). This module
  makes no password, no identity and no employee account.
- The sent invitation is one `PLT Party Role` row with the fixed role "Portal Invitation".
- Portal access is the `user` link of the Frappe Contact (frappe/contacts/doctype/contact/contact.json).
  It is set only when the invited person signs in with IDPass (`on_session_creation`). Before that
  the Contact has no user, so the portal shows the person nothing.
- One invitation links one Website User. A desk user or a user without an IDPass link is never
  linked, and no role is given.
"""

from __future__ import annotations

import frappe
from frappe import _

from platform_core.party import (
	CUSTOMER_ROLE,
	PARTY_CONTEXT,
	ROLE_DOCTYPE,
	_require_permission,
	_require_signed_in,
	role_record_name,
)
from platform_core.sdk.party_role import PortalAccess

INVITATION_ROLE = "Portal Invitation"
IDENTITY_LINK = "PLT Identity Link"
WEBSITE_USER = "Website User"
# Contacts that share one e-mail address; more than this is a data problem, not a portal case.
CONTACT_SCAN_LIMIT = 20


def invite_to_portal(contact: str, dry_run: object = True, preview_digest: object = None) -> dict:
	"""Preview or send the IDPass invitation of a customer Contact. The Contact stays unlinked."""
	_require_signed_in()
	name = contact.strip() if isinstance(contact, str) else ""
	if not name:
		frappe.throw(_("Enter the contact.", context=PARTY_CONTEXT), frappe.ValidationError)
	_require_permission("Contact", "write", doc=name)
	if not frappe.db.exists(ROLE_DOCTYPE, role_record_name(name, CUSTOMER_ROLE)):
		frappe.throw(
			_("Only a customer can be invited to the portal.", context=PARTY_CONTEXT), frappe.ValidationError
		)
	doc = frappe.get_doc("Contact", name)
	if doc.get("user"):
		frappe.throw(
			_("This contact already has portal access.", context=PARTY_CONTEXT), frappe.ValidationError
		)
	email = (doc.get("email_id") or "").strip()
	if not email:
		frappe.throw(_("The contact has no e-mail address.", context=PARTY_CONTEXT), frappe.ValidationError)
	from platform_core.identity import user_admin

	reply = user_admin.invite_user(email, doc.get("first_name"), doc.get("last_name"), dry_run, preview_digest)
	row = role_record_name(name, INVITATION_ROLE)
	if not reply.get("dry_run") and not frappe.db.exists(ROLE_DOCTYPE, row):
		frappe.get_doc({"doctype": ROLE_DOCTYPE, "name": row, "contact": name, "role": INVITATION_ROLE}).db_insert()
	return reply


def accept_portal_invitation(login_manager=None) -> PortalAccess | None:
	"""`on_session_creation`: link the invited customer Contact to the IDPass user signing in."""
	user = getattr(login_manager, "user", None) or getattr(frappe.session, "user", None)
	if not isinstance(user, str) or user in ("", "Guest", "Administrator"):
		return None
	if frappe.db.get_value("User", user, "user_type") != WEBSITE_USER or not frappe.db.exists(
		IDENTITY_LINK, {"user": user}
	):
		return None
	contacts = frappe.get_all(
		"Contact", filters={"email_id": user}, fields=["name", "user"], limit=CONTACT_SCAN_LIMIT
	)
	linked = next((row["name"] for row in contacts if row.get("user") == user), None)
	if linked is not None:
		return PortalAccess(linked, user)
	for row in contacts:
		# The customer role may have ended after the invitation was sent (PARTY-08).
		invited = all(
			frappe.db.exists(ROLE_DOCTYPE, role_record_name(row["name"], role))
			for role in (INVITATION_ROLE, CUSTOMER_ROLE)
		)
		if invited and not row.get("user"):
			frappe.db.set_value("Contact", row["name"], "user", user, update_modified=False)
			return PortalAccess(row["name"], user)
	return None
