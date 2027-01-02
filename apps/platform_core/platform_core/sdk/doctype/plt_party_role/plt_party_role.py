# SPDX-License-Identifier: MIT
import frappe
from frappe import _
from frappe.model.document import Document


class PLTPartyRole(Document):
	"""One role of a person (Contact) or an organization, kept without the sales or accounting app."""

	def validate(self):
		# A role row belongs to exactly one party: a person or an organization (PARTY-06, PARTY-07).
		if bool(self.contact) == bool(self.organization_id):
			frappe.throw(_("Enter either a contact or an organization ID.", context="platform_core.party"))
