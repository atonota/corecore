# SPDX-License-Identifier: MIT
"""Internal counter. Only `platform_core.quota_counter` writes it, with a row lock."""

import frappe
from frappe import _
from frappe.model.document import Document


class PLTQuotaCounter(Document):
	def validate(self) -> None:
		self._reject()

	def on_trash(self) -> None:
		self._reject()

	@staticmethod
	def _reject() -> None:
		frappe.throw(
			_("Quota counters are internal.", context="platform_core.access"), frappe.PermissionError
		)
