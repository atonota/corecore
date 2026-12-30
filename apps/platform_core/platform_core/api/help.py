"""HTTP entry points for field, component and page help (G-138). The rules are in `platform_core.shell.help`.

Translation reports and their MQM scores (CC-P312) are in `platform_core.shell.translation_quality`.

Contract: `contracts/platform_core-help.openapi.yaml`.
"""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.shell.help import get_component_help as read_component_help
from platform_core.shell.help import get_field_help as read_field_help
from platform_core.shell.help import get_help_coverage as read_help_coverage
from platform_core.shell.help import get_release_notes as read_release_notes
from platform_core.shell.help import get_route_help as read_route_help
from platform_core.shell.http import require_session
from platform_core.shell.request_policy import BootstrapQuery, validate_query
from platform_core.shell.translation_quality import DOCTYPE as TRANSLATION_REPORT
from platform_core.shell.translation_quality import FrappeTranslationReportStore, TranslationQuality


class FieldHelpQuery(BootstrapQuery):
	doctype: str
	fieldname: str
	language: str | None = None


class HelpCoverageQuery(BootstrapQuery):
	app: str


class RouteHelpQuery(BootstrapQuery):
	route: str
	language: str | None = None


class ReleaseNotesQuery(BootstrapQuery):
	language: str | None = None
	limit: int | str | None = None


class TranslationReportQuery(BootstrapQuery):
	source_text: str
	language: str
	suggestion: str
	context: str | None = None


class TranslationReviewQuery(BootstrapQuery):
	report: str
	errors: list | str


class TranslationQualityQuery(BootstrapQuery):
	language: str | None = None


class ComponentHelpQuery(BootstrapQuery):
	component_id: str
	language: str | None = None


# The shell metadata function checks the DocType permission and the field's permission level.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_field_help(doctype: str = "", fieldname: str = "", language: str | None = None) -> dict:
	"""Read the help of one field the current user can read. Changes no record."""
	user = require_session()
	validate_query(FieldHelpQuery)
	return read_field_help(doctype, fieldname, user, language or None)


# The service reads only current-site topics; the resolver checks the session user's roles.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_component_help(component_id: str = "", language: str | None = None) -> dict | None:
	"""Read the current user's component help. Missing help returns null."""
	user = require_session()
	validate_query(ComponentHelpQuery)
	answer = read_component_help(component_id, user, language or None)
	if answer is None:
		# Frappe omits message when a whitelisted function returns None. Keep the contract stable.
		frappe.response["message"] = None
	return answer


# The service reads only current-site route topics; the resolver checks the session user's roles.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_route_help(route: str = "", language: str | None = None) -> dict:
	"""Read the page help of one route, or the generic answer with the tenant support link."""
	user = require_session()
	validate_query(RouteHelpQuery)
	return read_route_help(route, user, language or None)


# `read_help_coverage` starts with `frappe.only_for("System Manager")`.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def get_help_coverage(app: str = "") -> dict:
	"""Report the share of fields with help in one installed application. System Manager only."""
	require_session()
	validate_query(HelpCoverageQuery)
	return read_help_coverage(app)


# CC-P314: release notes are product notes, the same for every signed-in user of the site.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=240, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_release_notes(language: str | None = None, limit: int | str | None = None) -> dict:
	"""Read the latest release notes in the user's language. Missing notes fall back to en-GB."""
	user = require_session()
	validate_query(ReleaseNotesQuery)
	return read_release_notes(user, language, limit)


def _translation_quality() -> TranslationQuality:
	return TranslationQuality(FrappeTranslationReportStore())


# Any signed-in user may report a wrong translation. The service writes only the caller's own report.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=30, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def report_translation(
	source_text: str = "", language: str = "", suggestion: str = "", context: str | None = None
) -> dict:
	"""Report a wrong translation with a suggestion. The same user and text open one report only."""
	user = require_session()
	validate_query(TranslationReportQuery)
	return _translation_quality().report(user, source_text, language, context, suggestion)


# The write right on the report DocType is checked before the service runs.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def review_translation_report(report: str = "", errors: list | str | None = None) -> dict:
	"""Mark the MQM errors of one report. The reviewer needs the write right on the report DocType."""
	require_session()
	validate_query(TranslationReviewQuery)
	frappe.has_permission(TRANSLATION_REPORT, "write", throw=True)
	return _translation_quality().review(report, errors if errors is not None else [])


# The read right on the report DocType is checked before the service runs.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def get_translation_quality(language: str | None = None) -> dict:
	"""Return the weighted MQM error total per language. The answer names no reporter."""
	require_session()
	validate_query(TranslationQualityQuery)
	frappe.has_permission(TRANSLATION_REPORT, "read", throw=True)
	return _translation_quality().scores(language or None)
