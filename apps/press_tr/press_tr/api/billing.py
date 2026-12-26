"""Billing endpoints of press_tr (AJA-1753, contracts/idempotency.md section 8)."""

import frappe
from frappe.rate_limiter import rate_limit

from press_tr import iyzico
from press_tr.api import rate_limit_namespace


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit_namespace("press_tr.api.billing.iyzico_webhook")
@rate_limit(limit=600, seconds=60)
def iyzico_webhook():
	"""iyzico calls this endpoint without a session. The signature over the raw body is the proof.

	``handle_notification`` checks the ``X-IYZ-SIGNATURE-V3`` header before it reads or writes a
	record. A wrong signature gets 401, a notification for another payment gets 422.
	"""
	return iyzico.handle_notification(
		frappe.request.get_data(cache=True, as_text=False),
		frappe.get_request_header(iyzico.SIGNATURE_HEADER),
	)


@frappe.whitelist(methods=["POST"])
def reconcile_payments(older_than_minutes: int = iyzico.RECONCILE_AFTER_MINUTES) -> dict:
	"""CC-P205: an operator compares the waiting iyzico payments with iyzico. No schedule runs it.

	Only a "System Manager" may start it. The answer lists the settled, failed, pending and review
	payment records of this run.
	"""
	frappe.only_for(iyzico.OPERATOR_ROLE)
	try:
		minutes = int(older_than_minutes)
	except (TypeError, ValueError):
		minutes = 0
	if minutes < 1:
		frappe.throw(frappe._("Enter the age of the payments in whole minutes.", context="press_tr"))
	return iyzico.reconcile_payments(minutes)
