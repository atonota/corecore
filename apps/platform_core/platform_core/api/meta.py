"""HTTP entry point for effective DocType metadata."""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.shell import number_bounds
from platform_core.shell.http import conditional_response, require_session
from platform_core.shell.metadata import compact_metadata, shared_schema
from platform_core.shell.metadata import get_doctype as read_doctype
from platform_core.shell.metadata_policy import validate_mobile_policy as check_mobile_policy
from platform_core.shell.request_policy import BootstrapQuery, MetadataQuery, NumberQuery, validate_query


# The shared metadata function authorizes the DocType for HTTP and in-process callers.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_doctype(doctype: str = "", surface: str = "web") -> dict | None:
	"""Read this site's real definition with the current user's field permissions."""
	user = require_session()
	validate_query(MetadataQuery)
	payload = read_doctype(doctype, user, surface=surface)
	return conditional_response(payload, user, compact_metadata)


# The shared metadata function authorizes the DocType before the conversion.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_schema(doctype: str = "", surface: str = "web") -> dict:
	"""Return the fixed-key shared schema: field names, types and labels in DocType order."""
	user = require_session()
	validate_query(MetadataQuery)
	payload = read_doctype(doctype, user, surface=surface)
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return shared_schema(payload)


# CC-80: the shared metadata function authorizes the DocType and the field before the comparison.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def check_number(doctype: str = "", fieldname: str = "", number: str = "", surface: str = "web") -> dict:
	"""Compare a value with the limits of a readable number field. The value is never written."""
	user = require_session()
	validate_query(NumberQuery)
	payload = read_doctype(doctype, user, surface=surface)
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return number_bounds.compare(payload, fieldname, number)


@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def validate_mobile_policy() -> dict:
	"""Check the site's metadata configuration for a System Manager."""
	frappe.only_for("System Manager", message=True)
	validate_query(BootstrapQuery)
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return check_mobile_policy()
