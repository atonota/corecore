# SPDX-License-Identifier: MIT
import hashlib

import frappe
from frappe.model.document import Document

from platform_core.commercial_consent import provider


class PLTCommercialConsent(Document):
	def autoname(self):
		self.name = hashlib.sha256(f"{self.channel}:{self.recipient.strip().lower()}".encode()).hexdigest()

	def validate(self):
		self.recipient = self.recipient.strip().lower()
		if not self.is_new() and (self.has_value_changed("recipient") or self.has_value_changed("channel")):
			frappe.throw(frappe._("The consent recipient and channel cannot change."))
		if self.status == "Rejected":
			self.confirmed_at = None
		if self.status == "Approved" and (
			not self.confirmed_at
			or frappe.utils.get_datetime(self.confirmed_at) > frappe.utils.now_datetime()
		):
			frappe.throw(frappe._("Approval requires a completed confirmation."))

	def on_update(self):
		if not self.flags.from_iys and self.has_value_changed("status"):
			provider().report(self.recipient, self.channel, self.status, self.confirmed_at)
