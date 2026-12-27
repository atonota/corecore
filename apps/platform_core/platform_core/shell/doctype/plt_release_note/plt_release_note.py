# SPDX-License-Identifier: MIT
"""The “Release Note” record: the note of one product version in one language (CC-P314)."""

import frappe
from frappe import _
from frappe.model.document import Document

DUPLICATE = "Version {0} already has a note in {1}. Edit that note instead."


class PLTReleaseNote(Document):
	def validate(self):
		self.version = (self.version or "").strip()
		self.content = (self.content or "").strip()
		duplicate = frappe.db.exists(
			"PLT Release Note",
			{"version": self.version, "language": self.language, "name": ["!=", self.name]},
		)
		if duplicate:
			frappe.throw(_(DUPLICATE).format(self.version, self.language), frappe.ValidationError)
