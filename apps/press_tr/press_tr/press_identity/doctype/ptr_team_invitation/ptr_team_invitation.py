# SPDX-License-Identifier: AGPL-3.0
from frappe.model.document import Document


class PTRTeamInvitation(Document):
	"""A single-use invitation link of one team for one email address (CC-08)."""
