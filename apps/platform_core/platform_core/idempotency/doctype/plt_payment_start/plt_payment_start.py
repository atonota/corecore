# SPDX-License-Identifier: MIT
"""Internal payment start record (CC-P359). Only `platform_core.api.billing` writes it, once."""

import frappe
from frappe import _
from frappe.model.document import Document


class PLTPaymentStart(Document):
	def before_insert(self) -> None:
		# Administrators hold the create right only for the endpoint. A hand-made record is refused.
		if not self.flags.get("from_billing_endpoint"):
			self._reject()

	def validate(self) -> None:
		# The billing endpoint inserts the record. A later change would alter a replayed answer.
		if not self.is_new():
			self._reject()

	def on_trash(self) -> None:
		self._reject()

	@staticmethod
	def _reject() -> None:
		frappe.throw(_("Payment start records are internal.", context="platform_core.billing"), frappe.PermissionError)
