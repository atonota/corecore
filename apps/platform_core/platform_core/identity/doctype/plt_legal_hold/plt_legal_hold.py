# SPDX-License-Identifier: MIT
"""Legal Hold: a user's personal records must stay unchanged (CC-P348)."""

from frappe.model.document import Document


class PLTLegalHold(Document):
	"""An active hold stops the retention cleanup of the user's ended memberships.

	See `platform_core.identity.membership_retention`. A hold is released by clearing Active.
	"""
