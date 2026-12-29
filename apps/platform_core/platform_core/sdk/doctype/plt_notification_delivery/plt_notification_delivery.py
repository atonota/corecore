# SPDX-License-Identifier: MIT
from frappe.model.document import Document


class PLTNotificationDelivery(Document):
	"""Result of one channel of one notification (CC-P433). See `platform_core.notification_deliveries`."""

	@staticmethod
	def clear_old_logs(days=None):
		"""Frappe's Log Settings clean-up calls this. The retention rule of each record wins over `days`."""
		from frappe.utils import getdate

		from platform_core.notification_deliveries import FrappeDeliveryStore, purge_expired

		purge_expired(FrappeDeliveryStore(), today=getdate())
