# SPDX-License-Identifier: MIT
import frappe
from frappe.model.document import Document

from platform_core.sdk import webhooks

TRANSLATION_CONTEXT = "platform_core.webhooks"


class PLTEventSubscription(Document):
	"""Stored receiver of one event for one company (CC-P241)."""

	def validate(self) -> None:
		# A new record and every address change are checked, also from the desk or a data import.
		# Switching `enabled` off needs no DNS answer. Each delivery checks the address again.
		if not self.is_new() and not self.has_value_changed("url"):
			return
		try:
			webhooks.check_target(self.url)
		except webhooks.TargetRefusedError:
			frappe.throw(
				frappe._(
					"The receiver address is not allowed. Use a public HTTPS address.",
					context=TRANSLATION_CONTEXT,
				),
				frappe.ValidationError,
			)
