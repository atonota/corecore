# SPDX-License-Identifier: MIT
"""Notification delivery list for the company administrator (CC-P433) and email retry (CC-P712).

Contract: `contracts/platform_core-notification-deliveries.openapi.yaml`. The rules are in
`platform_core.notification_deliveries`. A caller without the role gets 403, never 417.
"""

import frappe

from platform_core import notification_deliveries, notification_email_retry

TRANSLATION_CONTEXT = "platform_core.notification"


def _user_companies(user: str) -> list[str]:
	"""The caller's companies: the "Company" user permissions and the default company."""
	from platform_core.access.panel_reports import user_companies

	return user_companies(user)


def _today():
	from frappe.utils import getdate

	return getdate()


@frappe.whitelist(methods=["GET"])
def list_notification_deliveries(
	event_key=None, channel=None, status=None, start=0, page_length=None
) -> dict:
	"""A page of delivery results, the newest first. Each channel of a notification is one row."""
	reader = notification_deliveries.NotificationDeliveryReader(
		store=notification_deliveries.FrappeDeliveryStore(),
		user=frappe.session.user,
		roles=frappe.get_roles(),
		companies=_user_companies,
		today=_today(),
	)
	try:
		return reader.list_page(
			event_key=event_key, channel=channel, status=status, start=start, page_length=page_length
		)
	except notification_deliveries.DeliveryAccessDeniedError:
		frappe.throw(
			frappe._("Only a company administrator can read notification deliveries.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	except notification_deliveries.InvalidDeliveryQueryError:
		frappe.throw(
			frappe._("The notification delivery filters are not valid.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)


@frappe.whitelist(methods=["POST"])
def retry_failed_notification_emails(event_key=None) -> dict:
	"""Queue again only the failed email recipients of one event, within the limit and the backoff."""
	if not frappe.has_permission("Email Queue", "write"):
		frappe.throw(
			frappe._("Only a user who manages the Email Queue can retry notification emails.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	if not isinstance(event_key, str) or not event_key.strip() or len(event_key) > notification_deliveries.MAX_NAME:
		frappe.throw(frappe._("The event key is not valid.", context=TRANSLATION_CONTEXT), frappe.ValidationError)
	return notification_email_retry.site_email_retry().retry_failed(event_key.strip())
