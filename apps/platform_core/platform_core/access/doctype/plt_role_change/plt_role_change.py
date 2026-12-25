# SPDX-License-Identifier: MIT
from frappe.model.document import Document

from platform_core.access.role_history import may_record
from platform_core.audit_history import enforce_append_only_audit


class PLTRoleChange(Document):
	"""An audit entry belongs to the User save that produced it."""

	def validate(self) -> None:
		enforce_append_only_audit(self, "validate")

	def before_rename(self, *args, **kwargs) -> None:
		enforce_append_only_audit(self, "before_rename")

	def on_trash(self) -> None:
		enforce_append_only_audit(self, "on_trash")

	def has_permission(self, permtype="read", *, debug=False, user=None):
		if permtype == "create":
			return may_record(self, user)
		if permtype in {"write", "delete", "cancel", "submit", "amend"}:
			return False
		return super().has_permission(permtype, debug=debug, user=user)
