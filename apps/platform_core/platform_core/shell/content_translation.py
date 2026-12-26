"""Site-local translations for authorized text fields."""

import hashlib

import frappe

from platform_core.shell.doctype.plt_content_translation.plt_content_translation import translation_key
from platform_core.shell.metadata import get_doctype
from platform_core.shell.session_locale import IdentityViewMasker, _language, parse_language_tag

TRANSLATION = "PLT Content Translation"
TEXT_TYPES = {"Data", "Small Text", "Text", "Long Text", "Text Editor", "Markdown Editor"}


class ContentTranslations:
	def __init__(self, site, schema_reader, language_reader):
		self.site = site
		self.schema_reader = schema_reader
		self.language_reader = language_reader

	def source(self, doctype, name, fieldname, *, writing=False):
		user = self.site.session.user
		if not all(
			isinstance(key, str) and key.strip() and len(key) <= 140 for key in (doctype, name, fieldname)
		):
			raise frappe.ValidationError
		schema = self.schema_reader(doctype, user)["schema"]
		field = next((item for item in schema["fields"] if item["fieldname"] == fieldname), None)
		if (
			not field
			or schema["name"] == TRANSLATION
			or field["fieldtype"] not in TEXT_TYPES
			or field.get("hidden")
			or field.get("sensitivity") == "restricted"
			or (writing and field.get("read_only"))
			or IdentityViewMasker().masked_fields_for_view(doctype, {fieldname}, user)
		):
			raise frappe.PermissionError
		doc = self.site.get_doc(schema["name"], name)
		doc.check_permission("read")
		if writing:
			doc.check_permission("write")
		value = doc.get(fieldname)
		if value is not None and not isinstance(value, str):
			raise frappe.ValidationError
		return (doc.doctype, doc.name, fieldname), value

	def read(self, doctype, name, fieldname):
		key, source = self.source(doctype, name, fieldname)
		tag, root, _ = self.language_reader(self.site.session.user)
		for language in dict.fromkeys((tag, root)):
			row = self.site.db.get_value(
				TRANSLATION,
				translation_key(*key, language),
				["translated_value", "source_hash"],
				as_dict=True,
			)
			if row:
				return {"value": row.translated_value, "stale": row.source_hash != source_hash(source)}
		return {"value": source, "stale": False}

	def write(self, doctype, name, fieldname, language, value):
		key, source = self.source(doctype, name, fieldname, writing=True)
		parsed = parse_language_tag(language)
		if not parsed or not isinstance(value, str) or not value.strip():
			raise frappe.ValidationError
		tag = parsed[0]
		row_name = translation_key(*key, tag)
		if self.site.db.exists(TRANSLATION, row_name):
			row = self.site.get_doc(TRANSLATION, row_name)
		else:
			row = self.site.get_doc(
				doctype=TRANSLATION,
				source_doctype=key[0],
				source_name=key[1],
				source_field=fieldname,
				language=tag,
			)
		row.translated_value = value
		row.source_hash = source_hash(source)
		# ignore-permissions: Only source record and field writers may save through this private store.
		row.save(ignore_permissions=True)


def source_hash(value):
	return hashlib.sha256((value or "").encode()).hexdigest()


def content_translations() -> ContentTranslations:
	return ContentTranslations(frappe, get_doctype, _language)
