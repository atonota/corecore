# SPDX-License-Identifier: MIT
"""Site-local translations for authorized text fields."""

import hashlib

import frappe

from platform_core.locale_chain import parse_language_tag, resolve_locale_chain
from platform_core.shell.doctype.plt_content_translation.plt_content_translation import translation_key
from platform_core.shell.metadata import get_doctype
from platform_core.shell.session_locale import IdentityViewMasker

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
		field = next(
			(candidate for candidate in schema["fields"] if candidate["fieldname"] == fieldname), None
		)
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
		return self.site.get_doc(schema["name"], name)

	def read(self, doc, fieldname):
		key = (doc.doctype, doc.name, fieldname)
		source = source_value(doc, fieldname)
		tag, root = self.language_reader(self.site.session.user)[:2]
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

	def write(self, doc, fieldname, language, translated_value):
		key = (doc.doctype, doc.name, fieldname)
		source = source_value(doc, fieldname)
		parsed = parse_language_tag(language)
		if not parsed or not isinstance(translated_value, str) or not translated_value.strip():
			raise frappe.ValidationError
		tag = parsed[0]
		row_name = translation_key(*key, tag)
		# Only the authorized source supplies the key. Clients cannot set the digest or the row name.
		values = {"translated_value": translated_value, "source_hash": source_hash(source)}
		if self.site.db.exists(TRANSLATION, row_name):
			self.site.db.set_value(TRANSLATION, row_name, values)
			return
		self.site.get_doc(
			doctype=TRANSLATION,
			name=row_name,
			source_doctype=doc.doctype,
			source_name=doc.name,
			source_field=fieldname,
			language=tag,
			**values,
		).db_insert()


def source_value(doc, fieldname):
	source_text = doc.get(fieldname)
	if source_text is not None and not isinstance(source_text, str):
		raise frappe.ValidationError
	return source_text


def source_hash(source_text):
	return hashlib.sha256((source_text or "").encode()).hexdigest()


def reader_languages(user: str) -> tuple[str, str]:
	"""The reader's language tag and its root from the shared locale chain (CC-P268)."""
	chain = resolve_locale_chain(user, site=frappe)
	return chain.fallback_chain[0], chain.language


def content_translations() -> ContentTranslations:
	return ContentTranslations(frappe, get_doctype, reader_languages)
