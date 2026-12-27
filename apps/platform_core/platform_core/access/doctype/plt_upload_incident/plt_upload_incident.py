# SPDX-License-Identifier: MIT
import frappe
from frappe.model.document import Document

TRANSLATION_CONTEXT = "platform_core.access"
APPEND_ONLY = "Upload incident records cannot be changed or deleted."


class PLTUploadIncident(Document):
	"""A virus found in a panel upload (CC-P354). Only the scan service writes it. Nobody edits it."""

	def _refuse(self) -> None:
		frappe.throw(frappe._(APPEND_ONLY, context=TRANSLATION_CONTEXT), frappe.PermissionError)

	def validate(self) -> None:
		if not self.is_new() or not self.flags.get("from_upload_scan"):
			self._refuse()

	def before_rename(self, *args, **kwargs) -> None:
		self._refuse()

	def on_trash(self) -> None:
		self._refuse()

	def has_permission(self, permtype="read", *, debug=False, user=None):
		if permtype == "create":
			# Only the scan service creates an incident, and it marks the document for that.
			return bool(self.flags.ignore_permissions and self.flags.get("from_upload_scan"))
		if permtype in {"write", "delete", "cancel", "submit", "amend"}:
			return False
		return super().has_permission(permtype, debug=debug, user=user)
