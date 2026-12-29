"""HTTP entry points for collection summaries, list pages, list exports, versioned record saves, row order
and the organization delivery package."""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.company_rate_limit import company_rate_limit
from platform_core.sdk.delivery import (
	DeliveryPackage,
	PackageIncompleteError,
	PackageRefusedError,
	SiteSource,
	package_file_name,
)
from platform_core.shell.collection import read_list, read_list_query, read_query, read_summary
from platform_core.shell.collection_views import read_views
from platform_core.shell.document_status import cancel_record as cancel_document
from platform_core.shell.document_status import submit_record as submit_document
from platform_core.shell.http import no_store, require_session
from platform_core.shell.list_export import export_list as write_export
from platform_core.shell.list_export import read_query as read_export_query
from platform_core.shell.record_edit import save_record as save_versioned_record
from platform_core.shell.row_order import reorder_rows as reorder_versioned_rows
from platform_core.subscription import require_export

# CC-P199: company limits per 60 seconds. All users of one company share them.
# The per-user limits stay. Contract: `contracts/platform_core-collection.openapi.yaml`.
COMPANY_WINDOW_SECONDS = 60
SUMMARY_COMPANY_LIMIT = 600
EXPORT_COMPANY_LIMIT = 60
LIST_COMPANY_LIMIT = 1200


# read_summary applies DocType and field permissions before the permission-aware list query.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
@company_rate_limit(limit=SUMMARY_COMPANY_LIMIT, seconds=COMPANY_WINDOW_SECONDS)
def group_summary() -> dict:
	"""Return counts and an optional numeric statistic for visible records."""
	user = require_session()
	return read_summary(read_query(), user)


# G-70: get_doctype checks the DocType right, and frappe.get_list applies record rules and filters.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
@company_rate_limit(limit=EXPORT_COMPANY_LIMIT, seconds=COMPANY_WINDOW_SECONDS)
def export_list() -> None:
	"""Answer a CSV file of the visible list rows. Hidden and password fields never enter it."""
	user = require_session()
	query = read_export_query()
	# CC-166: the plan must hold the export capability before any row is read.
	require_export(query.doctype)
	write_export(query, user)


# read_list checks DocType, parent record and field permissions, then calls frappe.get_list (O-85).
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
@company_rate_limit(limit=LIST_COMPANY_LIMIT, seconds=COMPANY_WINDOW_SECONDS)
def list_records() -> list[dict]:
	"""Return one page of at most 20 readable rows."""
	user = require_session()
	return read_list(read_list_query(), user)


# CC-P411: read_views checks the DocType right and the read right of every view field.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def list_views(doctype: str) -> dict:
	"""Return the table view and the Kanban, Gantt and pivot views that open modules declare."""
	user = require_session()
	return read_views(doctype, user)


# CC-34: update_with_version locks the record and checks the write right; record_edit checks field rights.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def save_record() -> dict:
	"""Save a form only when it holds the latest version. An old form gets HTTP 409 and saves nothing."""
	user = require_session()
	if not frappe.has_permission("User", "read", doc=user, user=user):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	return save_versioned_record(user)


# CC-P380: document_status locks the record and checks the submit right on it before the version.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def submit_record() -> dict:
	"""Submit one draft at the version the member opened. A stale version gets HTTP 409."""
	user = require_session()
	if not frappe.has_permission("User", "read", doc=user, user=user):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	return submit_document(user)


# CC-P380: document_status locks the record and checks the cancel right on it before the version.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def cancel_record() -> dict:
	"""Cancel one submitted document at the version the member opened. A stale version gets HTTP 409."""
	user = require_session()
	if not frappe.has_permission("User", "read", doc=user, user=user):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	return cancel_document(user)


# CC-82: row_order checks the table field right, locks the record and checks its write right.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def reorder_rows() -> dict:
	"""Change the order of a child table by row names. A repeated or missing name changes nothing."""
	user = require_session()
	if not frappe.has_permission("User", "read", doc=user, user=user):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	return reorder_versioned_rows(user)


# CC-29: only a System Manager gets the package, and only for the site's own organization.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=5, seconds=3600, user_based=True, ip_based=False, methods=["POST"])
def organization_package(organization: str) -> None:
	"""Answer one archive with every module record and stored attachment of the site's organization.

	The archive is the reply itself. No download link and no File record is created.
	"""
	user = require_session()
	frappe.only_for("System Manager")
	# The package holds attachment content. SiteSource also checks the read right of each DocType.
	if not frappe.has_permission("File", "read", user=user):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	try:
		content = DeliveryPackage(SiteSource(user)).build(organization)
	except PackageRefusedError:
		# The message never names the requested or the site's organization.
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	except PackageIncompleteError:
		frappe.throw(
			frappe._("The package cannot hold every record and attachment. Nothing was sent."),
			frappe.ValidationError,
		)
	no_store()
	frappe.local.response.filename = package_file_name(organization.strip())
	frappe.local.response.filecontent = content
	frappe.local.response.type = "binary"
