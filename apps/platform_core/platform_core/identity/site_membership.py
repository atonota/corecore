# SPDX-License-Identifier: MIT
"""Membership of the site's own company, checked on every request (CC-10).

Each company has its own Frappe site. The site setting `keycloak_organization_id` names the company of
the site. A `PLT Organization Membership` record holds a user's membership of one company (G-160).

1. Sign-in opens a session only when the verified user has an active membership record of the site's
   company (`may_open_session`, CC-22). Sign-in never creates a membership. Then sign-in writes the active membership record of the site's company into the session data.
2. `session_policy.before_request` checks the membership again on every request. The session ends with
   401 `SessionExpired` when the user has no active membership of the site's company.
3. When a membership ends or its record is deleted, `close_membership` voids the saved permissions of
   the member. On the site of that company it also closes the member's sessions.
4. Deleting an active record leaves an ended record of the same user and company
   (`membership_deleted`). So a new sign-in after the deletion is refused too.

Only the site's own company counts. A membership of another company is never read or changed here, so
ending the A membership leaves the B site and its data open. A site without a company setting checks no
membership. Administrator is never refused.
"""

from __future__ import annotations

import frappe

MEMBERSHIP_DOCTYPE = "PLT Organization Membership"
ACTIVE = "active"
ENDED = "ended"
SITE_ORGANIZATION_KEY = "keycloak_organization_id"
# Session data field with the active membership record of the site's company at sign-in.
SESSION_FIELD = "platform_membership"
EXEMPT_USERS = frozenset({"", "Guest", "Administrator"})


def site_organization() -> str:
	"""The Keycloak organisation id of this site's company, or an empty text."""
	configured = frappe.conf.get(SITE_ORGANIZATION_KEY)
	return configured.strip() if isinstance(configured, str) else ""


def active_membership(user: str | None, organization: str, exclude: str | None = None) -> str | None:
	"""The name of the user's active membership record of `organization`, or None."""
	if not user or user in EXEMPT_USERS or not organization:
		return None
	filters = {"user": user, "organization": organization, "status": ACTIVE}
	if exclude:
		filters["name"] = ("!=", exclude)
	# Membership proof is system data. A member has no read right on the records (exception to G-3).
	return frappe.db.exists(MEMBERSHIP_DOCTYPE, filters) or None


def may_open_session(user: str | None) -> bool:
	"""True when the verified `user` may open a session on this site (CC-22).

	The user needs an active membership record of the site's company. An ended record or a record of
	another company does not count. A site without a company setting checks no membership.
	Administrator is never refused. The check only reads: it never creates a membership.
	"""
	if not user or user == "Guest":
		return False
	organization = site_organization()
	if not organization or user in EXEMPT_USERS:
		return True
	return active_membership(user, organization) is not None


def session_values(user: str | None) -> dict:
	"""Session data for a new session: the active membership of the site's company, or an empty text."""
	organization = site_organization()
	if not organization:
		return {}
	return {SESSION_FIELD: active_membership(user, organization) or ""}


def membership_ended(user: str | None, session_data) -> bool:
	"""True when `user` lost the membership of the site's company. Read again on every request."""
	organization = site_organization()
	if not organization or not user or user in EXEMPT_USERS:
		return False
	# A removed history row never grants access to the current company.
	return not active_membership(user, organization)


def close_membership(doc) -> None:
	"""Voids the saved permissions of a membership that ended or is deleted.

	Called by the membership record on update (when the status is not active) and on trash. The cached
	roles and permissions of the member are cleared, and so is the member's shell bootstrap cache. On the
	site of the record's company the member's sessions close, unless the member still has another active
	membership of that company. Other companies' memberships are left as they are.
	"""
	user = doc.get("user")
	if not user or user in EXEMPT_USERS:
		return
	frappe.clear_cache(user=user)
	from platform_core.shell.api import forget_user_bootstrap

	forget_user_bootstrap(user)
	organization = doc.get("organization")
	if organization and organization == site_organization():
		if not active_membership(user, organization, exclude=doc.get("name")):
			from frappe.sessions import clear_sessions

			clear_sessions(user=user, keep_current=False, force=True)


def membership_deleted(doc) -> None:
	"""Called by the membership record on trash, before Frappe removes the row.

	A deleted active record leaves an ended record, so the membership stays ended for the next sign-in.
	Deleting an ended record leaves nothing: an administrator then clears the history on purpose.
	"""
	if doc.get("status") == ACTIVE and doc.get("user") and doc.get("organization"):
		frappe.get_doc(
			{
				"doctype": MEMBERSHIP_DOCTYPE,
				"organization": doc.get("organization"),
				"user": doc.get("user"),
				"status": ENDED,
			}
		).insert()
	close_membership(doc)
