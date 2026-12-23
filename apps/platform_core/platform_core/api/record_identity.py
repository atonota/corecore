# SPDX-License-Identifier: MIT
"""HTTP entry point that resolves a surrogate ID to a record name (G-132, AJA-109).

Contract: `contracts/platform_core-record-identity.openapi.yaml`.
The surrogate IDs themselves are in `platform_core.record_identity`.
"""

import re

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from platform_core.record_identity import DOCTYPES, FIELD

SURROGATE_ID = re.compile(r"rid_[a-p]{32}")


# A caller without a session must get the same 404 as every other refusal (G-130), so Frappe's own
# 403 for a guest is not used. `find_readable` checks the read permission on the record.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
# The count is kept for each signed-in user, and for each address without a session
# (frappe/rate_limiter.py:152).
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def resolve_record(doctype: object = "", surrogate_id: object = "") -> dict:
	"""Return the name of the record with this surrogate ID, if the current user can read it.

	Every other case gets one fixed 404 reply. Changes no record.
	Both values are text. They are typed `object` so that a value of another type, for example
	a list in a JSON body, also gets the 404 reply and not Frappe's own type error.
	"""
	frappe.local.response_headers.update(
		{"Cache-Control": "private, no-store", "Vary": "Cookie, Authorization"}
	)
	name = find_readable(doctype, surrogate_id)
	if name is None:
		# The reply holds nothing of the request: a denied record and a missing one look the same.
		frappe.local.response["http_status_code"] = 404
		return {"error": {"code": "not_found", "message": _("Record not found.")}}
	return {"doctype": doctype, "name": name, "surrogate_id": surrogate_id}


def find_readable(doctype: object, surrogate_id: object) -> str | None:
	"""Return the record name only when the session user has the read permission on that record."""
	if frappe.session.user == "Guest":
		return None
	if not isinstance(doctype, str) or doctype not in DOCTYPES:
		return None
	if not isinstance(surrogate_id, str) or not SURROGATE_ID.fullmatch(surrogate_id):
		return None
	# Employee comes with ERPNext. A site without the type, or without the field yet, has no match.
	if not frappe.db.exists("DocType", doctype) or not frappe.get_meta(doctype).has_field(FIELD):
		return None
	name = frappe.db.get_value(doctype, {FIELD: surrogate_id}, "name")
	if not name:
		return None
	try:
		permitted = frappe.has_permission(doctype, "read", doc=name)
	except frappe.DoesNotExistError:
		# Another request deleted or renamed the record after the lookup. Frappe's own error
		# would name the record.
		return None
	return name if permitted else None
