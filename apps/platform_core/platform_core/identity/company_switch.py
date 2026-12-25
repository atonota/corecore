# SPDX-License-Identifier: MIT
"""Safe switch to another company of the same member (CC-72).

Each company has its own Frappe site (CC-10). The member opens the site of the target company and the
panel calls `platform_core.api.identity.switch_company` there. The switch runs in this order:

1. The target must be the company of this site. A site never loads another company's data.
2. The membership of the target company is read again from the database. A value saved in the session
   or in a cache is never trusted.
3. The context of the previous company is cleared: the cached roles and permissions of the member, the
   cached shell menu and the membership field of the session.
4. Only an active membership loads the menu of the new company. A suspended or ended membership gets
   403 and no data of the target company.

`session_policy.before_request` already ends a session without an active membership. The switch reads
the membership once more, so a membership suspended between the two reads is refused too.
"""

from __future__ import annotations

import frappe
from frappe import _

from platform_core.identity import site_membership

MAX_ORGANIZATION = 140


def switch_company(organization: object) -> dict:
	"""Switches the session user to the company of this site and returns its menu."""
	target = _organization(organization)
	user = frappe.session.user
	if not user or user in site_membership.EXEMPT_USERS or target != site_membership.site_organization():
		frappe.throw(
			_("This site does not serve that company.", context="platform_core.identity"),
			frappe.PermissionError,
		)
	membership = site_membership.active_membership(user, target)
	_clear_previous_company(user, membership)
	if not membership:
		frappe.throw(
			_("You have no active membership in that company.", context="platform_core.identity"),
			frappe.PermissionError,
		)
	from platform_core.shell.api import get_bootstrap

	return {"organization": target, "membership": membership, "bootstrap": get_bootstrap(user)}


def _clear_previous_company(user: str, membership: str | None) -> None:
	"""Voids every saved value of the previous company before anything of the target loads."""
	from platform_core.shell.api import forget_user_bootstrap

	frappe.clear_cache(user=user)
	forget_user_bootstrap(user)
	session = getattr(frappe.local, "session", None)
	if not session or session.get("data") is None:
		return
	session.data[site_membership.SESSION_FIELD] = membership or ""
	session_obj = getattr(frappe.local, "session_obj", None)
	if session_obj is not None:
		session_obj.update(force=True)


def _organization(organization: object) -> str:
	if not isinstance(organization, str) or not organization.strip():
		frappe.throw(
			_("Field {0} is required.", context="platform_core.identity").format("organization"),
			frappe.ValidationError,
		)
	organization_id = organization.strip()
	if len(organization_id) > MAX_ORGANIZATION:
		frappe.throw(
			_("Field {0} is longer than {1} characters.", context="platform_core.identity").format(
				"organization", MAX_ORGANIZATION
			),
			frappe.ValidationError,
		)
	return organization_id
