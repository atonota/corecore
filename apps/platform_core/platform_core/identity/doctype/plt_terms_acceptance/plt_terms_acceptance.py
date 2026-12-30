"""Terms Acceptance: the append-only record of a terms acceptance (AJA-1781)."""

import frappe
from frappe import _
from frappe.model.document import Document

DOCTYPE = "PLT Terms Acceptance"
# One acceptance per text, version, country and user, whatever language was shown (CC-P294).
UNIQUE_FIELDS = ("terms_id", "terms_version", "jurisdiction", "user")
UNIQUE_CONSTRAINT = "unique_terms_acceptance"


def on_doctype_update() -> None:
	frappe.db.add_unique(DOCTYPE, list(UNIQUE_FIELDS), constraint_name=UNIQUE_CONSTRAINT)


class PLTTermsAcceptance(Document):
	def validate(self) -> None:
		if not self.is_new():
			frappe.throw(
				_("A terms acceptance cannot be changed.", context="platform_core.identity"),
				frappe.PermissionError,
			)

	def before_rename(self, *args, **kwargs) -> None:
		frappe.throw(
			_("A terms acceptance cannot be changed.", context="platform_core.identity"),
			frappe.PermissionError,
		)

	def on_trash(self) -> None:
		frappe.throw(
			_("A terms acceptance cannot be deleted.", context="platform_core.identity"),
			frappe.PermissionError,
		)
