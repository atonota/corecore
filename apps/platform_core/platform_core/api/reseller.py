"""Reseller endpoints (G-169, G-170). The business rule is in `platform_core.reseller.customers`.

Contract: `contracts/platform_core-reseller.openapi.yaml`.
"""

import frappe

from platform_core.reseller import customers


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
