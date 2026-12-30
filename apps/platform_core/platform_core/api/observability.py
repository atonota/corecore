"""G-149 RUM collection point, CC-25 company response-time summary and CC-P193 Prometheus metrics.

Contract: `contracts/platform_core-observability.openapi.yaml`.
"""

import json

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.company_rate_limit import company_rate_limit
from platform_core.observability import response_time, rum

# CC-P193: the Keycloak client that Prometheus uses for its client-credentials token.
METRICS_SERVICE = "platform-metrics"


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


# The verified `platform-metrics` service claim authorizes the scrape; a browser sign-in has none.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_metrics(**query):
	"""Return the active company's p95, 5xx count and queue backlog in Prometheus text format."""
	# Imported here: the CC-25 contract tests load this module with a stand-in framework.
	from werkzeug.wrappers import Response

	from platform_core.identity.api import require_service_token
	from platform_core.observability import prometheus

	require_service_token(METRICS_SERVICE)
	query.pop("cmd", None)
	if query:
		frappe.throw(frappe._("The metrics endpoint accepts no parameters."), frappe.ValidationError)
	if not response_time.default_tracker().current_company():
		frappe.throw(frappe._("No company site is active for this request."), frappe.PermissionError)
	return Response(prometheus.default_exporter().render(), status=200, content_type=prometheus.CONTENT_TYPE)


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_label_fallbacks(**query):
	"""Expose only the active site's label counters to its administrators."""
	from werkzeug.wrappers import Response

	from platform_core.label_fallbacks import LabelFallbacks

	query.pop("cmd", None)
	reader = response_time.authorize_reader(query)
	if not frappe.has_permission("User", "read", doc=reader):
		frappe.throw(
			frappe._("Only a company administrator may read label counters."), frappe.PermissionError
		)
	return Response(
		LabelFallbacks(frappe.cache).render(), content_type="text/plain; version=0.0.4; charset=utf-8"
	)
