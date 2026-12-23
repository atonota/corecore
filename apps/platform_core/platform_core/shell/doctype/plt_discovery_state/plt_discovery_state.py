# SPDX-License-Identifier: MIT
"""The “Discovery State” record: one user's state of one discovery suggestion (G-140)."""

from contextvars import ContextVar

import frappe
from frappe.model.document import Document


class PLTDiscoveryState(Document):
	"""Written only through `platform_core.api.discovery`. The name comes from the user and the rule."""

	def has_permission(self, permtype="read", *, debug=False, user=None):
		if permtype == "create" and _pending.get() is self:
			current = frappe.session.user
			return bool(
				current and current != "Guest" and current == self.user == self.owner
				and (user is None or user == current) and self.is_new()
				and frappe.has_permission("User", "read", doc=current, user=current)
			)
		return super().has_permission(permtype, debug=debug, user=user)


_pending = ContextVar("discovery_state", default=None)
