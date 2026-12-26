# SPDX-License-Identifier: MIT
"""CC-P246: panel endpoints that run a report and download the PDF of a record (G-72).

Contract: `contracts/platform_core-reports.openapi.yaml`. The services live in
`platform_core.access.panel_reports`. A refusal is `frappe.PermissionError`, which Frappe answers
with HTTP 403.
"""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.access import panel_reports
from platform_core.shell.http import require_session


# The runner checks the Report role, the document type's report right and the GuardedReport gate.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=30, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def run_report(report_name: object = None, filters: object = None, job_id: object = None) -> dict:
	"""Run a report for the panel, or read the result of a queued heavy report with `job_id`."""
	user = require_session()
	runner = panel_reports.runner()
	if job_id not in (None, ""):
		return runner.poll(user, job_id)
	return runner.start(user, report_name, filters)


# The service checks the record's read and print rights and the print format before it renders.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=30, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def download_pdf(doctype: object = None, name: object = None, print_format: object = None) -> None:
	"""Answer the PDF of one record the user may read and print."""
	user = require_session()
	document = panel_reports.pdf_service().render(user, doctype, name, print_format)
	frappe.local.response["filename"] = document.filename
	frappe.local.response["filecontent"] = document.content
	frappe.local.response["type"] = "pdf"
	frappe.local.response_headers.update(
		{"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
	)
