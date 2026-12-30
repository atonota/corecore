"""Terms Version: one published text of a binding document for one country and language (AJA-1781, CC-P294)."""

import hashlib

import frappe
from frappe import _
from frappe.model.document import Document

KEY_FIELDS = ("terms_id", "terms_version", "jurisdiction", "locale")


def text_digest(text: str) -> str:
	"""Lowercase hex SHA-256 digest of the UTF-8 bytes of the text."""
	return hashlib.sha256(text.encode("utf-8")).hexdigest()


class PLTTermsVersion(Document):
	def validate(self) -> None:
		if not self.is_new():
			frappe.throw(
				_("A published terms version cannot be changed.", context="platform_core.identity"),
				frappe.PermissionError,
			)
		if frappe.db.exists(self.doctype, {field: self.get(field) for field in KEY_FIELDS}):
			frappe.throw(
				_("This terms version is already published.", context="platform_core.identity"),
				frappe.DuplicateEntryError,
			)
		# The digest always comes from the stored text. A value from the caller is not trusted.
		self.text_sha256 = text_digest(self.text or "")

	def on_trash(self) -> None:
		frappe.throw(
			_("A published terms version cannot be deleted.", context="platform_core.identity"),
			frappe.PermissionError,
		)
