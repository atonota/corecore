# SPDX-License-Identifier: AGPL-3.0
import frappe

from press_tr.press_identity.customer import team_admin
from press_tr.site_setup import HEADER, CompanySiteSetup, PressSiteService, SetupRequests


@frappe.whitelist(methods=["POST"])
def request_company_site(company_name: str) -> dict:
	"""Open one company site for one request number of the team (CC-04).

	The `Idempotency-Key` header carries the request number. A repeated request returns the first
	site. The same number with another company name is refused.
	"""
	team = team_admin({"company_name"})
	return CompanySiteSetup(SetupRequests(), PressSiteService()).request_site(
		team=team.name, request_id=frappe.get_request_header(HEADER), company_name=company_name
	)


@frappe.whitelist(methods=["GET"])
def company_site_progress(request_id: str) -> dict:
	"""Return the setup steps of one request number of the team (CC-70).

	The team owner or admin sees the last successful step and the current step. A number of
	another team gets the same 404 answer as an unknown number.
	"""
	team = team_admin({"request_id"})
	return CompanySiteSetup(SetupRequests(), PressSiteService()).progress(
		team=team.name, request_id=request_id
	)


# The verified `press-metrics` service token authorizes the scrape. A browser session has no such token.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def site_setup_metrics():
	"""Return the setup counts by status and the oldest open setup age as Prometheus text (CC-P195)."""
	# Imported here: the reviewed endpoints above keep their line numbers (dev/security).
	from werkzeug.wrappers import Response

	from press_tr.press_identity.service import require_metrics_client
	from press_tr.site_setup_metrics import CONTENT_TYPE, SetupMetrics

	require_metrics_client()
	headers = {"Content-Type": CONTENT_TYPE, "Cache-Control": "no-store"}
	return Response(SetupMetrics().render(), status=200, headers=headers)
