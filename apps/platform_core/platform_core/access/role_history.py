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

import frappe
from frappe.utils import now_datetime

from platform_core.identity import api as identity_api

HISTORY_DOCTYPE = "PLT Role Change"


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
	# ignore-permissions: the system writes the history after a permitted User save; nobody else writes it.
	frappe.get_doc(
		{
			"doctype": HISTORY_DOCTYPE,
			"organization": identity_api.site_organization(),
			"site": getattr(frappe.local, "site", None) or "",
			"member": doc.name,
			"changed_by": frappe.session.user,
			"changed_at": now_datetime(),
			"old_roles": _lines(old),
			"new_roles": _lines(new),
			"added_roles": _lines(new - old),
			"removed_roles": _lines(old - new),
		}
	).insert(ignore_permissions=True)
