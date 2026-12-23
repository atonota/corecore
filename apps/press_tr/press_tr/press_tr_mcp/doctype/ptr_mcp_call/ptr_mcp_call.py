# SPDX-License-Identifier: AGPL-3.0
import frappe
from frappe import _
from frappe.model.document import Document


class PTRMCPCall(Document):
	"""One row of the MCP call history. A row is written once and then never changes."""

	def validate(self):
		if not self.is_new():
			frappe.throw(
				_("MCP call history rows cannot be edited.", context="press_tr"), frappe.PermissionError
			)

	def on_trash(self):
		frappe.throw(
			_("MCP call history rows cannot be deleted.", context="press_tr"), frappe.PermissionError
		)
