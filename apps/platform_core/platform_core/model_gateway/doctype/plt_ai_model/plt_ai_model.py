import frappe
from frappe import _
from frappe.utils import cint

from platform_core.model_gateway.doctype.naming import UUIDNamedDocument
from platform_core.model_gateway.doctype.validation import encode_identifiers, encode_locales


class PLTAIModel(UUIDNamedDocument):
	def validate(self):
		self.capabilities = encode_identifiers(self.capabilities, "Capabilities", self.doctype)
		self.speech_locales = encode_locales(self.speech_locales, "Speech Locales", self.doctype)
		if cint(self.context_size) < 1:
			frappe.throw(_("Context size must be at least 1 token."))
		if cint(self.output_tokens_per_second) < 1:
			frappe.throw(_("Output speed must be at least 1 token per second."))
