# SPDX-License-Identifier: AGPL-3.0
import frappe
from frappe import _
from frappe.model.document import Document


class PTRVATRate(Document):
	def validate(self):
		if not 0 <= frappe.utils.flt(self.rate) < 100:
			frappe.throw(_("The VAT rate must be from 0 to less than 100.", context="press_tr"))
