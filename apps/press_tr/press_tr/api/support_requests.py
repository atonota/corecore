# SPDX-License-Identifier: AGPL-3.0
"""CW-P40: the customer owner reads the pending and active support requests of the own teams."""

import frappe
from frappe import _

from press_tr import support_requests
from press_tr.press_identity.customer import limit_user_requests, signed_in_customer

# The panel reads the list when the owner opens a page with the support banner.
LIST_LIMIT = 120
LIST_LIMIT_SECONDS = 3600


@frappe.whitelist(methods=["POST"])
def list_open_requests(limit: int = 20, start: int = 0) -> dict:
	"""List the pending and active support requests of the teams that the session user owns."""
	signed_in_customer({"limit", "start"})
	if not frappe.has_permission(support_requests.SUPPORT_ACCESS_DOCTYPE, "read"):
		frappe.throw(_("This Press request is not allowed.", context="press_tr"), frappe.PermissionError)
	limit_user_requests("press_tr.api.support_requests.list_open_requests", LIST_LIMIT, LIST_LIMIT_SECONDS)
	return support_requests.list_open(frappe.session.user, limit=limit, start=start)
