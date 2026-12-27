"""HTTP entry point for effective DocType metadata."""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.shell import number_bounds
from platform_core.shell.calculation import calculate as run_calculations
from platform_core.shell.content_translation import content_translations
from platform_core.shell.http import conditional_response, require_session
from platform_core.shell.metadata import check_required, compact_metadata, shared_schema
from platform_core.shell.metadata import get_doctype as read_doctype
from platform_core.shell.metadata_policy import validate_mobile_policy as check_mobile_policy
from platform_core.shell.record_edit import read_values
from platform_core.shell.request_policy import (
	BootstrapQuery,
	CalculationQuery,
	MetadataQuery,
	NumberQuery,
	RequiredCheckQuery,
	validate_query,
)
from platform_core.shell.text_normalization import (
	count_unnormalized_text_report,
	validate_unnormalized_text_query,
)


# The shared metadata function authorizes the DocType for HTTP and in-process callers.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_doctype(doctype: str = "", surface: str = "web", purpose: str = "display") -> dict | None:
	"""Read this site's real definition with the current user's field and purpose permissions."""
	user = require_session()
	validate_query(MetadataQuery)
	payload = read_doctype(doctype, user, surface=surface, purpose=purpose)
	return conditional_response(payload, user, compact_metadata)


# The shared metadata function authorizes the DocType before the conversion.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_schema(doctype: str = "", surface: str = "web", purpose: str = "display") -> dict:
	"""Return the fixed-key shared schema: field names, types and labels in DocType order."""
	user = require_session()
	validate_query(MetadataQuery)
	payload = read_doctype(doctype, user, surface=surface, purpose=purpose)
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return shared_schema(payload)


# CC-79: the shared metadata function authorizes the DocType. Nothing is saved.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def validate_required(doctype: str = "", values: dict | str | None = None, surface: str = "web") -> dict:
	"""Check the required fields of the DocType definition against form values without saving."""
	user = require_session()
	validate_query(RequiredCheckQuery)
	form_values = read_values(values)
	payload = read_doctype(doctype, user, surface=surface)
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return check_required(payload, form_values)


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


@frappe.whitelist(methods=["GET"])
def count_unnormalized_text(doctype: str | None = None) -> dict:
	"""Count stored plain-text fields and records outside Unicode NFC for a System Manager (CC-P254)."""
	frappe.only_for("System Manager", message=True)
	if not frappe.has_permission("DocType", "read"):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	query_doctype = validate_unnormalized_text_query()
	selected_doctype = doctype if doctype is not None else query_doctype
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return count_unnormalized_text_report(doctype=selected_doctype)


class TranslationQuery(BootstrapQuery):
	doctype: str
	name: str
	fieldname: str


class TranslationBody(TranslationQuery):
	language: str
	translated_value: str


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def read_translation(doctype: str, name: str, fieldname: str) -> dict:
	"""Read one field after checking source record and field permissions."""
	require_session()
	validate_query(TranslationQuery)
	translations = content_translations()
	source = translations.source(doctype, name, fieldname)
	source.check_permission("read")
	return translations.read(source, fieldname)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def write_translation(doctype: str, name: str, fieldname: str, language: str, translated_value: str) -> None:
	"""Save a translation only when the source field is writable."""
	require_session()
	validate_query(TranslationBody)
	translations = content_translations()
	source = translations.source(doctype, name, fieldname, writing=True)
	source.check_permission("read")
	source.check_permission("write")
	translations.write(source, fieldname, language, translated_value)
