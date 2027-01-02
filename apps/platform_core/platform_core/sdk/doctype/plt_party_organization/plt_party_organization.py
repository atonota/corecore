# SPDX-License-Identifier: MIT
from frappe.model.document import Document


class PLTPartyOrganization(Document):
	"""Small common-identity reference linking a counterparty organization ID to a provider record (PARTY-02)."""
