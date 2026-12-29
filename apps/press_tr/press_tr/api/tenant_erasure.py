# SPDX-License-Identifier: AGPL-3.0
"""CC-P225: HTTP method an operator calls to erase a closed tenant after its retention ends."""

import frappe
from frappe import _

from press_tr.press_identity.tenant_erasure import (
	CLOSURE_DOCTYPE,
	OPERATOR_ROLE,
	real_erasure_enabled,
	tenant_erasure,
)


@frappe.whitelist(methods=["POST"])
def erase_closed_tenant(closure: str) -> dict:
	"""Erase the backups, keys and Keycloak clients of one closure whose deletion date has passed."""
	frappe.only_for(OPERATOR_ROLE)
	if not real_erasure_enabled():
		frappe.throw(
			_("Real tenant erasure is turned off in Press Settings. Nothing was erased.", context="press_tr"),
			frappe.PermissionError,
		)
	if not isinstance(closure, str) or not closure:
		frappe.throw(_("Choose the organization closure to erase.", context="press_tr"))
	team = frappe.db.get_value(CLOSURE_DOCTYPE, closure, "team")
	if not team:
		frappe.throw(_("The organization closure {0} was not found.", context="press_tr").format(closure))
	# The server checks the user's right on this company before it reads or deletes anything.
	frappe.get_doc("Team", team).check_permission("write")
	return tenant_erasure().run(closure)
