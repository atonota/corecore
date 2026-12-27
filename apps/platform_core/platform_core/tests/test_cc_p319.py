# SPDX-License-Identifier: MIT
"""File suggestions on an isolated site with a local extractor."""

import unittest
from unittest.mock import Mock

from platform_core.tests.test_cc_116 import _Sandbox


class FileSuggestionTest(unittest.TestCase):
	def setUp(self):
		self.site = _Sandbox(self, "reader@cc-p319.test")
		self.site.frappe.local.site = "cc-p319"
		self.site.extractor = Mock(return_value={"value": "2026-12-27", "page": 3})

	def suggest(self, **hints):
		return self.site.sdk.suggest_from_file(self.site.doc, "end_date", self.site.file.name, **hints)[
			"suggestions"
		][0]

	def test_extractor_receives_document_language_and_direction(self):
		for language, direction in (("ar", "rtl"), ("tr-TR", "ltr"), ("ja", "vertical")):
			with self.subTest(direction=direction):
				self.suggest(expected_language=language, writing_direction=direction)
				request = self.site.extractor.call_args.args[0]
				self.assertEqual(
					(request.expected_language, request.writing_direction), (language, direction)
				)

	def test_seal_is_only_a_suggestion(self):
		for detected in (True, False):
			self.site.extractor.return_value["seal_detected"] = detected
			self.assertIs(self.suggest()["seal_detected"], detected)
		self.assertIsNone(self.site.doc.end_date)
		self.assertFalse(hasattr(self.site.doc, "seal_detected"))
		self.site.doc.save.assert_not_called()

	def test_extra_fields_and_non_boolean_seal_are_discarded(self):
		self.site.extractor.return_value.update(seal_detected="yes", owner="other", raw_text="private")
		self.assertEqual(
			self.suggest(),
			{"value": "2026-12-27", "source": {"file": self.site.file.name, "page": 3}},
		)

	def test_invalid_hints_do_not_read_file_or_run_extractor(self):
		for hints in ({"writing_direction": "auto"}, {"expected_language": "ar\ntext"}):
			with self.assertRaises(ValueError):
				self.suggest(**hints)
		self.site.file.get_content.assert_not_called()
		self.site.extractor.assert_not_called()
