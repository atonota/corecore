"""Internal bulk job record. Only the bulk job layer writes it (`platform_core.idempotency.bulk`)."""

import frappe
from frappe import _
from frappe.model.document import Document

from platform_core.idempotency.core import CONTEXT


class PLTBulkJobRow(Document):
	def validate(self) -> None:
		self._reject()

	def on_trash(self) -> None:
		self._reject()

	@staticmethod
	def _reject() -> None:
		frappe.throw(_("Bulk job records are internal.", context=CONTEXT), frappe.PermissionError)
