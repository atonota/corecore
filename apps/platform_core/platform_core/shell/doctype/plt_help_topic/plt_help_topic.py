"""The “Help Topic” record: help content linked to a field, component or route (G-138)."""

import frappe
from frappe import _
from frappe.model.document import Document

from platform_core.shell.help_content import (
	FIELD,
	HELP_URL_FIELDS,
	is_safe_help_url,
	layer_errors,
	publish_errors,
	target_errors,
)

# The platform's own editor. Every other editor writes tenant content only.
PLATFORM_EDITOR_ROLE = "System Manager"
APP_LAYER_CLOSED = "Only the platform team edits application help. Edit tenant help instead."
PUBLISH_WITHOUT_REVIEW = "Send the help topic to review before you publish it."

MESSAGES = {
	"document_type": "Select the document type of the field.",
	"fieldname": "Enter the field name.",
	"field_missing": "Field {1} does not exist in {0}.",
	"custom_field_layer": "Help on custom field {1} of {0} must be tenant content.",
	"component_id": "Enter the component identifier.",
	"route_pattern": "Enter the route pattern.",
	"target_type": "Select a valid target type.",
}


class PLTHelpTopic(Document):
	def __setup__(self):
		# An empty language applies to every language, not the user's or site's default.
		# Frappe calls this before insert copies defaults into missing fields.
		self.dont_update_if_missing.append("language")

	def validate(self):
		stored = self.get_doc_before_save()
		self._require_layer_right(stored.layer if stored else None)
		if publish_errors(self.status, stored.status if stored else None):
			frappe.throw(_(PUBLISH_WITHOUT_REVIEW), frappe.ValidationError)
		for fieldname in HELP_URL_FIELDS:
			value = self.get(fieldname)
			if not is_safe_help_url(value):
				frappe.throw(
					_("Help links must use HTTPS or a same-site relative path."), frappe.ValidationError
				)
			self.set(fieldname, value.strip() or None if value else None)
		field = None
		if self.target_type == FIELD and self.document_type and self.fieldname:
			if frappe.db.exists("DocType", self.document_type):
				field = frappe.get_meta(self.document_type).get_field(self.fieldname)
		errors = target_errors(
			self.as_dict(),
			field_exists=field is not None,
			field_is_custom=bool(field and field.get("is_custom_field")),
		)
		if errors:
			frappe.throw(
				_(MESSAGES[errors[0]]).format(frappe.bold(self.document_type), frappe.bold(self.fieldname)),
				frappe.ValidationError,
			)
		if self.target_type == FIELD:
			# The version of a field's help is compared with this application's version.
			self.app = frappe.get_doctype_app(self.document_type)

	def on_trash(self):
		self._require_layer_right(self.layer)

	def _require_layer_right(self, stored_layer: str | None) -> None:
		"""Stop an editor without the platform role from writing application content (G-138)."""
		platform_editor = PLATFORM_EDITOR_ROLE in frappe.get_roles()
		if layer_errors(self.layer, stored_layer, platform_editor=platform_editor):
			frappe.throw(_(APP_LAYER_CLOSED), frappe.PermissionError)
