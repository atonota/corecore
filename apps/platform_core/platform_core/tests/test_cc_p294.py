# SPDX-License-Identifier: MIT
"""CC-P294: pick the binding text by country and language, and keep its digest on acceptance.

Expected behaviour comes from task CC-P294 and `contracts/terms_acceptance.schema.json`:

- A published terms version carries `jurisdiction`, `locale`, `document_type` and `text_sha256`.
- CC-P294-A: a user in Turkey accepts the Turkish text. The acceptance record keeps the version,
  the language and the SHA-256 digest of the text.
- CC-P294-B: there is no Turkish text for `GB` and the user picks Turkish. The `en-GB` text is
  shown and the record keeps `en-GB`.
- CC-P294-C: the text of a published version is changed. The change is refused and the old
  digest stays valid.

The texts are synthetic placeholders. The real legal content is written by legal counsel.
Each test publishes its own versions under its own terms id.
"""

import hashlib
import json

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.identity import terms_acceptance
from platform_core.identity.terms_acceptance import (
	ACCEPTANCE_DOCTYPE,
	VERSION_DOCTYPE,
	TermsAcceptanceRefused,
	accept,
	publish_version,
	record,
	select_terms,
)

TERMS = "test-cc-p294-terms"
VERSION = "2026-12-26"
SUBJECT = "00000000-0000-4000-8000-000000000294"
TR_TEXT = "Deneme koşul metni TR. Bu metin hukuki içerik değildir."
GB_TEXT = "Sample terms text GB. This text is not legal content."


def sha256(text: str) -> str:
	return hashlib.sha256(text.encode("utf-8")).hexdigest()


class TestCCP294(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		frappe.db.delete(ACCEPTANCE_DOCTYPE, {"terms_id": TERMS})
		frappe.db.delete(VERSION_DOCTYPE, {"terms_id": TERMS})
		publish_version(
			TERMS, VERSION, jurisdiction="TR", locale="tr", document_type="terms_of_use", text=TR_TEXT
		)
		publish_version(
			TERMS, VERSION, jurisdiction="GB", locale="en-GB", document_type="terms_of_use", text=GB_TEXT
		)

	def test_a_turkish_user_accepts_turkish_text_and_record_keeps_digest(self):
		shown = select_terms(TERMS, "TR", "tr")
		self.assertEqual(shown["locale"], "tr")
		self.assertEqual(shown["text"], TR_TEXT)
		self.assertEqual(shown["text_sha256"], sha256(TR_TEXT))

		saved = record(
			accept(TERMS, shown["terms_version"], shown["locale"], SUBJECT, jurisdiction="TR").name
		)

		self.assertEqual(saved["terms_version"], VERSION)
		self.assertEqual(saved["shown_locale"], "tr")
		self.assertEqual(saved["jurisdiction"], "TR")
		self.assertEqual(saved["text_sha256"], sha256(TR_TEXT))

	def test_b_missing_turkish_text_in_gb_falls_back_to_en_gb(self):
		shown = select_terms(TERMS, "GB", "tr")
		self.assertEqual(shown["locale"], "en-GB")
		self.assertEqual(shown["jurisdiction"], "GB")
		self.assertEqual(shown["text"], GB_TEXT)

		saved = record(
			accept(TERMS, shown["terms_version"], shown["locale"], SUBJECT, jurisdiction="GB").name
		)

		self.assertEqual(saved["shown_locale"], "en-GB")
		self.assertEqual(saved["text_sha256"], sha256(GB_TEXT))
		# The client cannot claim a Turkish text that GB never published.
		with self.assertRaises(TermsAcceptanceRefused):
			accept(TERMS, VERSION, "tr", SUBJECT, jurisdiction="GB")

	def test_c_changing_published_text_is_refused_and_old_digest_stays(self):
		before = record(accept(TERMS, VERSION, "tr", SUBJECT, jurisdiction="TR").name)
		name = frappe.db.get_value(VERSION_DOCTYPE, {"terms_id": TERMS, "jurisdiction": "TR", "locale": "tr"})

		doc = frappe.get_doc(VERSION_DOCTYPE, name)
		doc.text = "Changed text."
		with self.assertRaises(frappe.PermissionError):
			doc.save()
		with self.assertRaises(TermsAcceptanceRefused):
			publish_version(
				TERMS,
				VERSION,
				jurisdiction="TR",
				locale="tr",
				document_type="terms_of_use",
				text="Changed text.",
			)

		self.assertEqual(frappe.db.get_value(VERSION_DOCTYPE, name, "text_sha256"), sha256(TR_TEXT))
		self.assertEqual(select_terms(TERMS, "TR", "tr")["text_sha256"], sha256(TR_TEXT))
		self.assertEqual(record(before["acceptance_id"])["text_sha256"], sha256(TR_TEXT))

	def test_c_text_changed_behind_the_doctype_is_not_accepted(self):
		name = frappe.db.get_value(VERSION_DOCTYPE, {"terms_id": TERMS, "jurisdiction": "TR", "locale": "tr"})
		frappe.db.set_value(VERSION_DOCTYPE, name, "text", "Changed text.", update_modified=False)

		with self.assertRaises(TermsAcceptanceRefused):
			accept(TERMS, VERSION, "tr", SUBJECT, jurisdiction="TR")
		self.assertEqual(frappe.db.count(ACCEPTANCE_DOCTYPE, {"terms_id": TERMS}), 0)

	def test_unknown_document_type_and_country_are_refused(self):
		with self.assertRaises(TermsAcceptanceRefused):
			publish_version(
				TERMS, "x", jurisdiction="TR", locale="tr", document_type="cookie_banner", text="x"
			)
		with self.assertRaises(TermsAcceptanceRefused):
			publish_version(TERMS, "x", jurisdiction="tr", locale="tr", document_type="imprint", text="x")
		with self.assertRaises(TermsAcceptanceRefused):
			select_terms(TERMS, "DE", "tr")

	def test_contract_lists_new_fields_with_descriptions(self):
		schema = json.loads(terms_acceptance.contract_file().read_text(encoding="utf-8"))
		version = schema["$defs"]["terms_version"]
		for field in ("jurisdiction", "locale", "document_type", "text_sha256"):
			self.assertIn(field, version["required"])
			self.assertTrue(version["properties"][field]["description"])
		self.assertEqual(
			set(version["properties"]["document_type"]["enum"]), set(terms_acceptance.DOCUMENT_TYPES)
		)
		self.assertIn("text_sha256", schema["required"])
		for meta in (frappe.get_meta(VERSION_DOCTYPE), frappe.get_meta(ACCEPTANCE_DOCTYPE)):
			for field in meta.fields:
				self.assertTrue(field.description, f"{meta.name}.{field.fieldname}")
