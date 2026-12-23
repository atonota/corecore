# SPDX-License-Identifier: MIT
from frappe.model.document import Document

from platform_core.access.role_history import may_record


class PLTRoleChange(Document):
	"""An audit entry belongs to the User save that produced it."""

	def has_permission(self, permtype="read", *, debug=False, user=None):
		if permtype == "create":
			return may_record(self, user)
		if permtype in {"write", "delete", "cancel", "submit", "amend"}:
			return False
		return super().has_permission(permtype, debug=debug, user=user)
