"""HTTP entry point for effective DocType metadata."""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.shell.calculation import calculate as run_calculations
from platform_core.shell.http import conditional_response, require_session
from platform_core.shell.metadata import compact_metadata, shared_schema
from platform_core.shell.metadata import get_doctype as read_doctype
from platform_core.shell.metadata_policy import validate_mobile_policy as check_mobile_policy
from platform_core.shell.record_edit import read_values
from platform_core.shell.request_policy import (
	BootstrapQuery,
	CalculationQuery,
	MetadataQuery,
	validate_query,
)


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


# CC-84: the shared metadata function authorizes the DocType. Nothing is saved.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def calculate(doctype: str = "", values: dict | str | None = None, surface: str = "web") -> dict:
	"""Run the declared read-only calculations from the source values in the form.

	A value the client sends for a calculated field is never used.
	"""
	user = require_session()
	validate_query(CalculationQuery)
	form_values = read_values(values)
	payload = read_doctype(doctype, user, surface=surface)
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return run_calculations(payload, form_values)


@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def validate_mobile_policy() -> dict:
	"""Check the site's metadata configuration for a System Manager."""
	frappe.only_for("System Manager", message=True)
	validate_query(BootstrapQuery)
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return check_mobile_policy()
