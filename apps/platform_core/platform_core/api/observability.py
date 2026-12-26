"""G-149 RUM collection point and CC-25 company response-time summary endpoint.

Contract: `contracts/platform_core-observability.openapi.yaml`.
"""

import json

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.company_rate_limit import company_rate_limit
from platform_core.observability import response_time, rum


# The sign-in page is a measured journey too, so guests may send a beacon.
# The beacon names no person and the server adds none, so there is no record permission to check.
@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=120, seconds=60, methods=["POST"])
# CC-42: one company's busy traffic cannot use up another company's share.
@company_rate_limit(limit=600, seconds=60)
def collect_rum(**beacon) -> dict:
	"""Store one web-vitals beacon after the checks. Refuses any field that is not in the contract."""
	# Frappe's v1 method route copies the method path into `cmd`; it is not part of the beacon.
	beacon.pop("cmd", None)
	if isinstance(beacon.get("metrics"), str):
		try:
			beacon["metrics"] = json.loads(beacon["metrics"])
		except ValueError:
			beacon["metrics"] = None
	rum.store(rum.clean_beacon(beacon))
	return {"stored": True}


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_response_times(**query) -> dict:
	"""Read the calculated request durations of the active company. Refuses any foreign field."""
	query.pop("cmd", None)
	reader = response_time.authorize_reader(query)
	if not frappe.has_permission("User", "read", doc=reader):
		frappe.throw(
			frappe._("Only a company administrator may read response times."),
			frappe.PermissionError,
		)
	return response_time.read_current_company_summary()


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_label_fallbacks(**query):
	"""Expose only the active site's label counters to its administrators."""
	from werkzeug.wrappers import Response

	from platform_core.observability.label_fallbacks import LabelFallbacks

	query.pop("cmd", None)
	reader = response_time.authorize_reader(query)
	if not frappe.has_permission("User", "read", doc=reader):
		frappe.throw(
			frappe._("Only a company administrator may read label counters."), frappe.PermissionError
		)
	return Response(
		LabelFallbacks(frappe.cache).render(), content_type="text/plain; version=0.0.4; charset=utf-8"
	)
