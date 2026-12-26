# SPDX-License-Identifier: MIT
from frappe.model.document import Document


class PLTUndeliveredEvent(Document):
	"""Notification that was not delivered after three tries (CC-P241). See `platform_core.sdk.webhooks`."""
