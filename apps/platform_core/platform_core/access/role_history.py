# SPDX-License-Identifier: MIT
"""CC-36: every saved change of a member's roles is written to the role history.

Frappe runs `record_role_change` as the `on_update` event of User (hooks.py). The event runs only
after the record is saved. A role that is picked on the form and then cancelled never reaches the
event, and a refused save stops before it. So the history holds only successful changes.

One `PLT Role Change` record holds the site's company, the site, the member, the user who saved,
the time, and the old and new roles. A save that leaves the roles the same writes nothing.
The record never holds a session key or any other value of the session.
"""

from __future__ import annotations

from contextvars import ContextVar

import frappe
from frappe.utils import now_datetime


HISTORY_DOCTYPE = "PLT Role Change"
_pending = ContextVar("saved_user_role_change", default=None)


def may_record(history, user=None) -> bool:
	"""Only the current save hook can create its own audit row."""
	current = frappe.session.user
	return (
		_pending.get() is history
		and history.is_new()
		and bool(current)
		and current == history.changed_by
		and (user is None or user == current)
	)



def _roles(doc) -> set[str]:
	if doc is None:
		return set()
	return {row.role for row in doc.get("roles") or [] if row.role}


def _lines(roles: set[str]) -> str:
	return "\n".join(sorted(roles))


def record_role_change(doc, method=None, *args, **kwargs) -> None:
	"""Write one history record when the saved User has other roles than before."""
	old = _roles(doc.get_doc_before_save())
	new = _roles(doc)
	if old == new:
		return
	organization = frappe.conf.get("keycloak_organization_id")
	history = frappe.get_doc(
		{
			"doctype": HISTORY_DOCTYPE,
			"organization": organization.strip() if isinstance(organization, str) else "",
			"site": getattr(frappe.local, "site", None) or "",
			"member": doc.name,
			"changed_by": frappe.session.user,
			"changed_at": now_datetime(),
			"old_roles": _lines(old),
			"new_roles": _lines(new),
			"added_roles": _lines(new - old),
			"removed_roles": _lines(old - new),
		}
	)
	context_token = _pending.set(history)
	try:
		history.insert()
	finally:
		_pending.reset(context_token)
