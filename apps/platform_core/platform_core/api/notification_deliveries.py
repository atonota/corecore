# SPDX-License-Identifier: MIT
"""Notification delivery list for the company administrator (CC-P433).

Contract: `contracts/platform_core-notification-deliveries.openapi.yaml`. The rules are in
`platform_core.notification_deliveries`. A caller without the role gets 403, never 417.
"""

import frappe

from platform_core import notification_deliveries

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
