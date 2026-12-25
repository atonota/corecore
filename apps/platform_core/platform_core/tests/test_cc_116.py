# SPDX-License-Identifier: MIT
"""CC-116: suggest a field value from an attached file.

Expected behaviour comes from task CC-116:

- CC-116-A: a sample document holds a date. The date is suggested with its source page.
- CC-116-B: the file is no longer shared with the user. The extractor does not run.

Each case builds its own cc-116 sandbox: its own site settings, record, user, file and
extractor stand-in. The test calls the SDK entry point `platform_core.sdk.suggest_from_file`
with the production extractor lookup, so only the extractor app is represented. The record
type lives only in this test. The product gets no new data model.
"""

import importlib
import logging
import sys
import types
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

DOCTYPE = "CC116 Contract"
EXTRACTOR_PATH = "cc116_extractor.extract"
SAMPLE_TEXT = b"Sayfa 1: Sozlesme. Sayfa 2: Bitis tarihi 13.11.2026. Musteri: Ornek A.S."


def _field(name, fieldtype, length=0):
	return Obj(
		fieldname=name, fieldtype=fieldtype, options="", length=length, hidden=0, read_only=0, permlevel=0
	)


class _Meta(Obj):
	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type="read"):
		return [field.fieldname for field in self.fields]

	def get_permlevel_access(self, permission_type="read"):
		return [0]

	def get_table_fields(self):
		return []


class _SampleExtractor:
	"""Stand-in for an installed extractor app. It answers more than the target value."""

	def __init__(self, page=2, date_text="2026-11-13"):
		self.calls = []
		self.page = page
		self.date_text = date_text

	def __call__(self, request):
		self.calls.append(request)
		return {
			"value": self.date_text,
			"page": self.page,
			"text": request.content.decode(),
			"customer": "Ornek A.S.",
		}


class _Sandbox:
	"""One cc-116 site: its own settings, record, file, permissions and extractor."""

	def __init__(self, test, user, file_shared=True):
		self.meta = _Meta(
			name=DOCTYPE,
			fields=[_field("end_date", "Date"), _field("title", "Data")],
			istable=False,
			custom=True,
			module="CC116",
		)
		self.doc = Obj(doctype=DOCTYPE, name=f"{user}-contract", modified="v1", end_date=None, save=Mock())
		self.file = Obj(
			doctype="File",
			name=f"{user}-file",
			file_name="sozlesme.pdf",
			attached_to_doctype=DOCTYPE,
			attached_to_name=self.doc.name,
			is_folder=0,
			get_content=Mock(return_value=SAMPLE_TEXT),
		)
		self.file_shared = file_shared
		self.extractor = _SampleExtractor()

		def has_permission(doctype, ptype="read", doc=None, **kwargs):
			if doc is self.file:
				return self.file_shared and ptype == "read"
			return doc is self.doc

		def get_doc(doctype, name):
			if doctype == "File" and name == self.file.name:
				return self.file
			raise LookupError(name)

		self.frappe = types.ModuleType("frappe")
		self.frappe.__dict__.update(
			_=lambda text, context=None: text,
			conf={"sdk_ai_fields": {DOCTYPE: ["end_date", "title"]}, "ai_file_extractor": EXTRACTOR_PATH},
			session=Obj(user=user),
			local=Obj(module_app={}),
			has_permission=has_permission,
			get_meta=lambda doctype: self.meta,
			get_doc=get_doc,
			get_hooks=lambda hook=None, *args, **kwargs: (
				[EXTRACTOR_PATH] if hook == "ai_file_extractors" else []
			),
			get_attr=lambda path: self.extractor if path == EXTRACTOR_PATH else None,
			scrub=lambda text: text.lower(),
			DoesNotExistError=LookupError,
			clear_messages=lambda: None,
		)
		test.enterContext(patch.dict("sys.modules", {"frappe": self.frappe}))
		# Each site loads the product modules again against its own framework stand-in.
		for name in ("platform_core.ai.fields", "platform_core.sdk"):
			sys.modules.pop(name, None)
		ai_package = importlib.import_module("platform_core.ai")
		test.enterContext(
			patch.object(
				ai_package, "fields", importlib.import_module("platform_core.ai.fields"), create=True
			)
		)
		self.sdk = importlib.import_module("platform_core.sdk")

	def suggest(self, fieldname="end_date"):
		return self.sdk.suggest_from_file(self.doc, fieldname, self.file.name)


class CC116SampleDateTest(unittest.TestCase):
	"""CC-116-A runs on its own site with its own user, record and shared file."""

	def setUp(self):
		self.site = _Sandbox(self, "cc116a.yazar@example.test")

	def test_date_in_sample_document_is_suggested_with_source_page(self):
		with self.assertNoLogs(level=logging.DEBUG):
			answer = self.site.suggest()

		self.assertEqual(
			answer,
			{
				"type": "file-suggestion",
				"field": "end_date",
				"suggestions": [{"value": "2026-11-13", "source": {"file": self.site.file.name, "page": 2}}],
			},
		)
		self.assertEqual(len(self.site.extractor.calls), 1)
		request = self.site.extractor.calls[0]
		self.assertEqual((request.fieldname, request.fieldtype), ("end_date", "Date"))
		# Only the target value leaves the extractor. The raw text and other values stay out.
		self.assertNotIn("Ornek", repr(answer))
		# The suggestion is a preview. The record stays as it was.
		self.assertIsNone(self.site.doc.end_date)
		self.site.doc.save.assert_not_called()

	def test_extractor_outside_the_permitted_list_does_not_run(self):
		self.site.frappe.conf["ai_file_extractor"] = "other_app.extract"
		answer = self.site.suggest()
		self.assertEqual(answer["suggestions"], [])
		self.assertEqual(self.site.extractor.calls, [])

	def test_value_that_is_not_a_date_is_dropped(self):
		self.site.extractor.date_text = "13 Kasim"
		self.assertEqual(self.site.suggest()["suggestions"], [])
		self.site.extractor.date_text = "2026-11-13"
		self.site.extractor.page = 0
		self.assertEqual(self.site.suggest()["suggestions"], [])

	def test_field_closed_to_ai_reads_no_file(self):
		self.site.frappe.conf["sdk_ai_fields"] = {DOCTYPE: ["title"]}
		with self.assertRaises(PermissionError):
			self.site.suggest()
		self.site.file.get_content.assert_not_called()
		self.assertEqual(self.site.extractor.calls, [])

	def test_missing_file_is_refused(self):
		with self.assertRaises(PermissionError):
			self.site.sdk.suggest_from_file(self.site.doc, "end_date", "cc116-missing-file")
		self.assertEqual(self.site.extractor.calls, [])

	def test_folder_is_refused(self):
		self.site.file.is_folder = 1
		with self.assertRaises(PermissionError):
			self.site.suggest()
		self.site.file.get_content.assert_not_called()
		self.assertEqual(self.site.extractor.calls, [])


class CC116UnsharedFileTest(unittest.TestCase):
	"""CC-116-B runs on its own site with its own user, record and a file no longer shared."""

	def setUp(self):
		self.site = _Sandbox(self, "cc116b.yazar@example.test", file_shared=False)

	def test_extractor_does_not_run_for_unshared_file(self):
		with self.assertNoLogs(level=logging.DEBUG), self.assertRaises(PermissionError):
			self.site.suggest()

		self.assertEqual(self.site.extractor.calls, [])
		self.site.file.get_content.assert_not_called()
		self.assertIsNone(self.site.doc.end_date)
		self.site.doc.save.assert_not_called()

	def test_share_removed_during_extraction_drops_the_suggestion(self):
		self.site.file_shared = True
		extractor = self.site.extractor

		def extract_then_unshare(request):
			answer = extractor(request)
			self.site.file_shared = False
			return answer

		self.site.frappe.get_attr = lambda path: extract_then_unshare
		answer = self.site.suggest()
		self.assertEqual(len(extractor.calls), 1)
		self.assertEqual(answer["suggestions"], [])


if __name__ == "__main__":
	unittest.main()
