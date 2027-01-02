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
from platform_core.shell.public_listing import DEFAULT_PAGE_LENGTH, default_public_listing_service
from platform_core.shell.public_page import (
	DENIED_SOURCE_MESSAGE,
	apply_not_found_response,
	apply_public_page_headers,
	default_public_page_service,
	not_found_payload,
)
from platform_core.shell.public_page import TRANSLATION_CONTEXT as PUBLIC_PAGE_TRANSLATION_CONTEXT
from platform_core.shell.request_policy import (
	BootstrapQuery,
	PublicPageListingQuery,
	PublicPageQuery,
	validate_query,
)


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
	# The service gives a missing and an unreadable record the same refusal, so it runs first.
	link = default_page_preview_service().create_preview_link(
		doctype=doctype,
		name=name,
		snapshot=snapshot,
		expires_in=expires_in,
	)
	if not frappe.has_permission(link.doctype, "read", doc=link.name, user=user):
		frappe.throw(
			frappe._(DENIED_MESSAGE, context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	return link.to_dict()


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


# Public pages project only sanitized published fields of the site's single selected source.
# Draft, private, scheduled, wrong-language and closed-language pages return a uniform 404.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, methods=["GET"])
def get_public_page(route: object = "", language: object = None) -> dict[str, object]:
	"""Read one published public page projection for the active company site and open language."""
	validate_query(PublicPageQuery)
	published_page = default_public_page_service().find_published_page(route=route, language=language)
	if published_page is None:
		apply_not_found_response()
		return not_found_payload()
	apply_public_page_headers()
	return published_page.to_dict()


# CC-P619: the Listing Page reuses the public page checks, so drafts and internal fields never count.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, methods=["GET"])
def get_public_page_listing(
	prefix: object = "", language: object = None, start: object = 0, page_length: object = DEFAULT_PAGE_LENGTH
) -> dict[str, object]:
	"""List permitted published page summaries of the active company site and their total."""
	validate_query(PublicPageListingQuery)
	listing = default_public_listing_service().list_published_pages(
		prefix=prefix, language=language, start=start, page_length=page_length
	)
	apply_public_page_headers()
	return listing.to_dict()


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_public_page_source() -> dict[str, object]:
	"""Read the active public page publication source configuration as an authorized company member."""
	user = require_session()
	validate_query(BootstrapQuery)
	source_config = default_public_page_service().read_source_config()
	if frappe.db.exists("DocType", source_config.selected_doctype):
		if not frappe.has_permission(source_config.selected_doctype, "read", user=user):
			frappe.throw(
				frappe._(DENIED_SOURCE_MESSAGE, context=PUBLIC_PAGE_TRANSLATION_CONTEXT),
				frappe.PermissionError,
			)
	return source_config.to_dict()
