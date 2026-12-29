# SPDX-License-Identifier: MIT
"""Event subscription endpoints (CC-P241). Contract: contracts/platform_core-webhooks.openapi.yaml.

The rules are in `platform_core.sdk.webhooks`. Only a “System Manager” or a “Tenant Admin” of the
site calls these endpoints. The role check comes before the field check: a caller without the role
gets 403, never 417.

A subscription delivers the events of one company, so its caller must belong to that company (TEN-06).
The companies of a user come from Frappe through `platform_core.access.panel_reports.user_companies`.
"""

import frappe

from platform_core.sdk import webhooks

ADMIN_ROLES = frozenset({"System Manager", "Tenant Admin"})
TRANSLATION_CONTEXT = "platform_core.webhooks"


class AlreadyQueuedError(frappe.ValidationError):
	"""The stored notification is already queued or already redelivered."""

	http_status_code = 409


def _require_admin() -> None:
	if frappe.session.user != "Administrator" and not ADMIN_ROLES & set(frappe.get_roles()):
		frappe.throw(
			frappe._("No permission to manage event subscriptions.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)


def _require_company_member(company: object) -> None:
	"""Refuse a company that Frappe does not give the caller. A missing company stays a field error."""
	if frappe.session.user == "Administrator" or not isinstance(company, str) or not company.strip():
		return
	from platform_core.access.panel_reports import user_companies

	if company.strip() not in user_companies(frappe.session.user):
		frappe.throw(
			frappe._("No permission to receive the events of this company.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)


@frappe.whitelist(methods=["POST"])
def create_event_subscription(event: object = None, company: object = None, url: object = None) -> dict:
	"""Stores an event subscription after the address passes the request forgery guard.

	The answer holds the signing secret once. An internal network address is refused.
	A company outside the caller's companies is refused with 403.
	"""
	_require_admin()
	_require_company_member(company)
	try:
		return webhooks.for_current_site().subscribe(event, company, url)
	except webhooks.TargetRefusedError:
		frappe.throw(
			frappe._(
				"The receiver address is not allowed. Use a public HTTPS address.",
				context=TRANSLATION_CONTEXT,
			),
			frappe.ValidationError,
		)
	except webhooks.SubscriptionFieldError:
		frappe.throw(
			frappe._("Event name, company and receiver address are required.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)


@frappe.whitelist(methods=["POST"])
def redeliver_undelivered_event(name: object = None) -> dict:
	"""Queues one new delivery try for a stored undelivered notification.

	A notification that is already queued or redelivered is refused with 409.
	"""
	_require_admin()
	try:
		return webhooks.for_current_site().redeliver(name)
	except webhooks.UndeliveredNotFoundError:
		frappe.throw(
			frappe._("The undelivered notification was not found.", context=TRANSLATION_CONTEXT),
			frappe.DoesNotExistError,
		)
	except webhooks.AlreadyQueuedError:
		frappe.throw(
			frappe._(
				"This notification is already queued or already redelivered.", context=TRANSLATION_CONTEXT
			),
			AlreadyQueuedError,
		)
