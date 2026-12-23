# SPDX-License-Identifier: MIT
"""The “Discovery State” record: one user's state of one discovery suggestion (G-140)."""

from frappe.model.document import Document


class PLTDiscoveryState(Document):
	"""Written only through `platform_core.api.discovery`. The name comes from the user and the rule."""
