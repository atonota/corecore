# SPDX-License-Identifier: MIT
from frappe.model.document import Document


class PLTCompanyAddress(Document):
	"""A reservation is written once by platform_core.identity.company_address and never edited."""

	def has_permission(self, permtype="read", *, debug=False, user=None):
		if permtype in {"write", "delete", "cancel", "submit", "amend"}:
			return False
		return super().has_permission(permtype, debug=debug, user=user)
