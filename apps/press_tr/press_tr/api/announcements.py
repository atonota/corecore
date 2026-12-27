# SPDX-License-Identifier: AGPL-3.0
"""CW-P47: a signed-in customer reads the active and upcoming service announcements."""

import frappe
from frappe import _

from press_tr import service_announcements
from press_tr.press_identity.customer import limit_user_requests, signed_in_customer

# The panel reads the band when a page opens.
LIST_LIMIT = 120
LIST_LIMIT_SECONDS = 3600


@frappe.whitelist(methods=["POST"])
def list_service_announcements() -> dict:
	"""Show the same service announcements to every signed-in customer. They hold no team data."""
	signed_in_customer(set())
	if not frappe.has_permission(service_announcements.ANNOUNCEMENT_DOCTYPE, "read"):
		frappe.throw(_("This Press request is not allowed.", context="press_tr"), frappe.PermissionError)
	limit_user_requests(
		"press_tr.api.announcements.list_service_announcements", LIST_LIMIT, LIST_LIMIT_SECONDS
	)
	return service_announcements.list_shown()
