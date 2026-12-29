# SPDX-License-Identifier: MIT
"""Sub-processor list: one published version of the list (CC-P338)."""

import frappe
from frappe import _
from frappe.model.document import Document

CONTEXT = "platform_core.privacy"


class PLTSubprocessorList(Document):
	def validate(self) -> None:
		if not self.is_new():
			frappe.throw(
				_("A published sub-processor list cannot be changed.", context=CONTEXT),
				frappe.PermissionError,
			)

	def on_trash(self) -> None:
		frappe.throw(
			_("A published sub-processor list cannot be deleted.", context=CONTEXT),
			frappe.PermissionError,
		)
