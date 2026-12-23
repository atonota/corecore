# SPDX-License-Identifier: MIT
from frappe.model.document import Document


class PLTRoleChange(Document):
	"""One saved change of a member's roles (CC-36). See `platform_core.access.role_history`."""
