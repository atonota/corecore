import frappe
from frappe import _

from platform_core.model_gateway import routing
from platform_core.model_gateway.doctype.naming import UUIDNamedDocument
from platform_core.model_gateway.doctype.validation import encode_identifiers


class PLTAIRoute(UUIDNamedDocument):
	def validate(self):
		self.task = (self.task or routing.COMPLETION_TASK).strip()
		if self.task not in routing.SUPPORTED_TASKS:
			frappe.throw(_("Select a valid gateway task.", context="PLT AI Route"))
		if self.data_policy == "masked" and self.has_value_changed("data_policy"):
			frappe.only_for("PLT AI Manager", message=True)
		self.required_capabilities = encode_identifiers(
			self.required_capabilities, "Required Capabilities", self.doctype
		)
		if not self.targets:
			frappe.throw(_("Add at least one model and API target."))
		seen = set()
		for target in self.targets:
			model, api = target.model, target.api
			if any(not isinstance(name, str) or not name or name != name.strip() for name in (model, api)):
				frappe.throw(_("Each target must use valid model and API document names."))
			if (model, api) in seen:
				frappe.throw(_("Each model and API pair may appear only once."))
			seen.add((model, api))
