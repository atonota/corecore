"""Reseller endpoints (G-169, G-170). The business rule is in `platform_core.reseller.customers`.

Contract: `contracts/platform_core-reseller.openapi.yaml`.
"""

import frappe

from platform_core.reseller import commissions, customers


@frappe.whitelist(methods=["GET"])
def list_customers(start: object = 0, page_length: object = customers.MAX_PAGE_LENGTH) -> list[dict]:
	"""Returns one page of the customers linked to the reseller tenant (G-150).

	“Reseller Admin” and “Reseller Assistant”.
	"""
	return customers.list_customers(start, page_length)


@frappe.whitelist(methods=["GET"])
def customer_status(customer_tenant: str = "") -> dict:
	"""Returns the site status of one linked customer. Any other customer gets 403."""
	return customers.customer_status(customer_tenant)


@frappe.whitelist(methods=["POST"])
def request_customer(customer_name: str = "", contact_email: str = "", market: str = "") -> dict:
	"""Opens a request for a new customer tenant. “Reseller Admin” only.

	With `market`, the tenant is placed in a data region that may serve it (CC-P339).
	"""
	return customers.request_customer(customer_name, contact_email, market)


@frappe.whitelist(methods=["POST"])
def approve_customer_request(request: str = "") -> dict:
	"""Approves one pending customer request. “Platform Operator” only."""
	return customers.approve_customer_request(request)


# ResellerCommissionService enforces Reseller Admin role and scopes queries to the serving site.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def list_commissions(start: object = 0, page_length: object = commissions.MAX_PAGE_LENGTH) -> list[dict]:
	"""Returns one page of earned and reversed commission entries for the serving reseller site."""
	return commissions.list_commissions_endpoint(start=start, page_length=page_length)


# ResellerCommissionService enforces Platform Operator role before writing a dated rate record.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def set_commission_rate(
	commission_rate: str = "",
	effective_from: str | None = None,
	decision_note: str = "",
) -> dict:
	"""Records a dated reseller commission percentage setting. “Platform Operator” only."""
	return commissions.set_commission_rate_endpoint(
		commission_rate=commission_rate,
		effective_from=effective_from,
		decision_note=decision_note,
	)


# ResellerCommissionService enforces Platform Operator role before writing an earned row.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def record_paid_invoice(
	customer_tenant: str = "",
	invoice_number: str = "",
	net_amount: str = "",
	currency: str = "TRY",
	paid_on: str | None = None,
	payment_reference: str = "",
) -> dict | None:
	"""Records earned reseller commission for a linked customer's paid invoice. “Platform Operator” only."""
	return commissions.record_paid_invoice_endpoint(
		customer_tenant=customer_tenant,
		invoice_number=invoice_number,
		net_amount=net_amount,
		currency=currency,
		paid_on=paid_on,
		payment_reference=payment_reference,
	)


# ResellerCommissionService enforces Platform Operator role before writing a reversal row.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def record_invoice_refund(
	invoice_number: str = "",
	refund_reference: str = "",
	refunded_on: str | None = None,
	net_amount: str | None = None,
) -> dict:
	"""Claws back earned reseller commission for a refunded customer invoice. “Platform Operator” only."""
	return commissions.record_invoice_refund_endpoint(
		invoice_number=invoice_number,
		refund_reference=refund_reference,
		refunded_on=refunded_on,
		net_amount=net_amount,
	)
