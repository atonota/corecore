"""HTTP entry point for shell bootstrap."""

from pathlib import Path

import frappe
from frappe.rate_limiter import rate_limit
from werkzeug.wrappers import Response

from platform_core.shell.bootstrap import compact_bootstrap
from platform_core.shell.bootstrap import get_bootstrap as read_bootstrap
from platform_core.shell.http import conditional_response, require_session
from platform_core.shell.page_preview import (
	DEFAULT_PREVIEW_SECONDS,
	DENIED_MESSAGE,
	TRANSLATION_CONTEXT,
	apply_preview_no_store_headers,
	default_page_preview_service,
)
from platform_core.shell.request_policy import BootstrapQuery, validate_query


# No record selector is accepted. Identity comes from the session cookie, and
# the native Sidebar resolver checks permissions on every navigation target.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_bootstrap() -> dict | None:
	"""Read the current user's installed applications and permitted navigation."""
	user = require_session()
	validate_query(BootstrapQuery)
	payload = read_bootstrap(user)
	return conditional_response(payload, user, compact_bootstrap)


@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, methods=["GET"])
def record_preview_image() -> Response:
	"""Serve the same static card for every record route."""
	path = Path(frappe.get_app_path("platform_core", "shell", "record_preview.png"))
	return Response(
		path.read_bytes(),
		mimetype="image/png",
		headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"},
	)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def create_page_preview_link(
	doctype: object = None,
	name: object = None,
	snapshot: object = None,
	expires_in: object = DEFAULT_PREVIEW_SECONDS,
) -> dict[str, object]:
	"""Issue a signed time-limited preview address for a draft page or snapshot the caller may read."""
	apply_preview_no_store_headers()
	user = require_session()
	if isinstance(doctype, str) and isinstance(name, str) and doctype.strip() and name.strip():
		if not frappe.has_permission(doctype.strip(), "read", doc=name.strip(), user=user):
			frappe.throw(
				frappe._(DENIED_MESSAGE, context=TRANSLATION_CONTEXT),
				frappe.PermissionError,
			)
	return (
		default_page_preview_service()
		.create_preview_link(
			doctype=doctype,
			name=name,
			snapshot=snapshot,
			expires_in=expires_in,
		)
		.to_dict()
	)


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def open_page_preview(token: object = None) -> dict[str, object]:
	"""Open a signed draft or snapshot preview isolated from live publication and shared caches."""
	apply_preview_no_store_headers()
	user = require_session()
	preview = default_page_preview_service().open_preview(token=token)
	if not frappe.has_permission(preview.doctype, "read", doc=preview.name, user=user):
		frappe.throw(
			frappe._(DENIED_MESSAGE, context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	return preview.to_dict()
