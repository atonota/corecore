# SPDX-License-Identifier: MIT
import frappe
from frappe import _
from frappe.model.document import Document

CONTEXT = "platform_core.model_gateway"


class PLTAISettings(Document):
	def validate(self):
		# The site's required connection is one complete target, or nothing (CC-153).
		if bool(self.required_api) != bool(self.required_model):
			frappe.throw(
				_("Choose both the required connection and its model, or leave both empty.", context=CONTEXT)
			)
		if not self.required_api:
			return
		account = frappe.db.get_value("PLT AI API", self.required_api, "account")
		provider = frappe.db.get_value("PLT AI Account", account, "provider") if account else None
		if not provider or frappe.db.get_value("PLT AI Model", self.required_model, "provider") != provider:
			frappe.throw(
				_(
					"The required model does not belong to the provider of the required connection.",
					context=CONTEXT,
				)
			)
