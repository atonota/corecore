"""HTTP entry points for saved list views (G-70). The rules are in `platform_core.shell.list_view_rules`.

Contract: `contracts/platform_core-list-view.openapi.yaml`.
Each user reads and changes only their own views. The body never names a user.
"""

from typing import Any

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.shell.http import require_session
from platform_core.shell.list_view import delete_view, get_views, save_view
from platform_core.shell.request_policy import BootstrapQuery, validate_query


class SavedViewsQuery(BootstrapQuery):
	doctype: str


class SavedViewChange(BootstrapQuery):
	doctype: str
	view: Any = None
	delete: Any = None


def _invalid() -> None:
	frappe.throw(
		frappe._("The request has invalid parameters.", context="shell.request"),
		frappe.ValidationError,
	)


# The service reads only the session user's own views of a DocType the user may read.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_saved_views(doctype: str = "") -> dict:
	"""Read the current user's saved views of one DocType list. Changes no record."""
	user = require_session()
	validate_query(SavedViewsQuery)
	return get_views(user, doctype)


# The service changes only the session user's own views. Unknown keys such as `user` are rejected.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def save_saved_view(doctype: str = "", view: object = None, delete: object = None) -> dict:
	"""Create, change or delete one of the current user's saved views. Returns the views after the change."""
	user = require_session()
	validate_query(SavedViewChange)
	# Exactly one of the two keys. An explicit null counts as sent, as in the contract.
	if ("view" in frappe.form_dict) == ("delete" in frappe.form_dict) or (view is None and delete is None):
		_invalid()
	if delete is not None:
		return delete_view(user, doctype, delete)
	return save_view(user, doctype, view)
