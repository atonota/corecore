"""Reseller customers (G-169, G-170). The endpoints are in `platform_core.api.reseller`.

A tenant is its own Frappe site. The reseller tenant of a call is the site that serves it.
A reseller sees only the customers linked to that site. The reseller never reads the business
data of a customer tenant: these functions return the link fields only.
"""

import frappe
from frappe import _
from frappe.utils import now_datetime, validate_email_address

from platform_core.audit_history import AuditEvent, append_audit_event

from platform_core.data_region import TenantPlacement

LINK = "PLT Reseller Customer Link"
REQUEST = "PLT Reseller Customer Request"
RESELLER_ADMIN = "Reseller Admin"
RESELLER_ASSISTANT = "Reseller Assistant"
PLATFORM_OPERATOR = "Platform Operator"
READERS = (RESELLER_ADMIN, RESELLER_ASSISTANT)
MAX_NAME = 140
# G-150: the list is paged on the server. The default page is also the largest page.
MAX_PAGE_LENGTH = 100


class InvalidInput(frappe.ValidationError):
	http_status_code = 400


def _whole(raw: object, name: str, low: int, high: int | None) -> int:
	"""A whole number from a query parameter, or 400."""
	try:
		number = int(raw) if type(raw) is int or (type(raw) is str and raw.isdecimal()) else None
	except (TypeError, ValueError):
		number = None
	if number is None or isinstance(raw, bool) or number < low or (high is not None and number > high):
		frappe.throw(_("{0} must be a whole number in range.").format(name), InvalidInput)
	return number


def reseller_tenant() -> str:
	return frappe.local.site


def require(roles: tuple[str, ...]) -> None:
	"""Refuses the session user with 403 unless it holds one of the roles."""
	if set(roles).isdisjoint(frappe.get_roles()):
		frappe.throw(_("You are not permitted to do this."), frappe.PermissionError)


def list_customers(start: object = 0, page_length: object = MAX_PAGE_LENGTH) -> list[dict]:
	"""One page of linked customers, sorted by site name. A short page is the last page."""
	require(READERS)
	start = _whole(0 if start in (None, "") else start, "start", 0, 2147483647)
	page_length = _whole(
		MAX_PAGE_LENGTH if page_length in (None, "") else page_length, "page_length", 1, MAX_PAGE_LENGTH
	)
	# ignore-permissions: reseller roles have no DocType permission on Reseller Customer Link; query is scoped to the serving reseller tenant.
	# list-limit: one reseller's customer links. Server paging is the task of G-150.
	rows = frappe.get_all(
		LINK,
		filters={"reseller_tenant": reseller_tenant()},
		fields=["customer_tenant", "customer_name", "site_status"],
		# The index `reseller_tenant_customer_tenant_index` serves both the filter and the order.
		order_by="customer_tenant asc",
		limit_start=start,
		limit_page_length=page_length,
		ignore_permissions=True,
	)
	return [
		{
			"customer_tenant": row.customer_tenant,
			"customer_name": row.customer_name,
			"status": row.site_status,
		}
		for row in rows
	]


def customer_status(customer_tenant: str) -> dict:
	require(READERS)
	row = None
	if isinstance(customer_tenant, str) and customer_tenant.strip():
		row = frappe.db.get_value(
			LINK,
			{"reseller_tenant": reseller_tenant(), "customer_tenant": customer_tenant.strip()},
			["customer_tenant", "customer_name", "site_status"],
			as_dict=True,
		)
	if not row:
		# The same answer for a missing customer and for the customer of another reseller.
		frappe.throw(_("You are not permitted to see this customer."), frappe.PermissionError)
	return {
		"customer_tenant": row.customer_tenant,
		"customer_name": row.customer_name,
		"status": row.site_status,
	}


def request_customer(
	customer_name: str,
	contact_email: str,
	market: str | None = None,
	placement: TenantPlacement | None = None,
) -> dict:
	"""Open a pending request. With a market, the tenant gets a data region first (CC-P339).

	A market that no Hetzner or AWS region may serve stops the request before it is stored.
	"""
	require((RESELLER_ADMIN,))
	name = (customer_name or "").strip() if isinstance(customer_name, str) else ""
	email = (contact_email or "").strip() if isinstance(contact_email, str) else ""
	if not name or len(name) > MAX_NAME:
		frappe.throw(_("Enter the customer name. It can have at most {0} characters.").format(MAX_NAME))
	if not email or not validate_email_address(email):
		frappe.throw(_("Enter a valid contact e-mail address."))
	region = None
	if isinstance(market, str) and market.strip():
		region = (placement or TenantPlacement()).place(market)
	# ignore-permissions: Reseller Admin has no direct DocType create permission on Reseller Customer Request; server sets reseller_tenant, status, and requested_by.
	doc = frappe.get_doc(
		doctype=REQUEST,
		reseller_tenant=reseller_tenant(),
		customer_name=name,
		contact_email=email,
		status="Pending",
		requested_by=frappe.session.user,
		market=region["market"] if region else None,
		data_region=region["data_region"] if region else None,
		data_provider=region["provider"] if region else None,
	).insert(ignore_permissions=True)
	answer = {"name": doc.name, "status": doc.status}
	if region:
		answer.update(market=region["market"], data_region=region["data_region"], data_zone=region["zone"])
	return answer


def approve_customer_request(request: str) -> dict:
	require((PLATFORM_OPERATOR,))
	if not isinstance(request, str) or not frappe.db.exists(REQUEST, request):
		frappe.throw(_("The customer request does not exist."), frappe.DoesNotExistError)
	doc = frappe.get_doc(REQUEST, request, for_update=True)
	doc.check_permission("write")
	if doc.status != "Pending":
		frappe.throw(_("Only a pending customer request can be approved."))
	doc.status = "Approved"
	doc.approved_by = frappe.session.user
	doc.approved_on = now_datetime()
	doc.save()
	append_audit_event(AuditEvent.activity("record.approved", REQUEST, doc.name), runtime=frappe)
	return {"name": doc.name, "status": doc.status}
