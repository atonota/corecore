# SPDX-License-Identifier: MIT
"""CC-P399 endpoints refuse a guest and a user who cannot see the linked record.

The stand-in site of `ai/tests/test_cc_p399.py` replaces Frappe, Suite and the model gateway.
Every refusal happens before a model call, a draft or a document write.
"""

import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[2]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))

from platform_core.ai.tests.test_cc_p399 import (  # noqa: E402
	HIDDEN_TEXT,
	HIDDEN_TITLE,
	OUTSIDER,
	Denied,
	NotFound,
	WriterSiteCase,
)


class WriterEndpointRefusalTests(WriterSiteCase):
	def assert_nothing_sent_or_written(self):
		self.model.assert_not_called()
		self.assertEqual(self.site.saved, [])
		self.assertEqual(self.site.cache.values, {})

	def test_open_document_guest_denied(self):
		with self.assertRaises(Denied):
			self.call("open_document", "DOC-1", user="Guest")
		self.assert_nothing_sent_or_written()

	def test_open_document_foreign_data_denied(self):
		with self.assertRaises(NotFound) as denied:
			self.call("open_document", "DOC-1", user=OUTSIDER)
		self.assertNotIn(HIDDEN_TITLE, str(denied.exception))
		self.assertNotIn(HIDDEN_TEXT, str(denied.exception))
		self.assert_nothing_sent_or_written()

	def test_draft_document_guest_denied(self):
		with self.assertRaises(Denied):
			self.call("draft_document", "DOC-1", "Bir taslak yaz", user="Guest")
		self.assert_nothing_sent_or_written()

	def test_draft_document_foreign_data_denied(self):
		with self.assertRaises(NotFound):
			self.call("draft_document", "DOC-1", "Bir taslak yaz", user=OUTSIDER)
		self.assert_nothing_sent_or_written()

	def test_apply_draft_guest_denied(self):
		draft = self.call("draft_document", "DOC-1", "Bir taslak yaz")
		with self.assertRaises(Denied):
			self.call("apply_draft", draft["draft"], user="Guest")
		self.assertEqual(self.site.saved, [])

	def test_apply_draft_foreign_data_denied(self):
		draft = self.call("draft_document", "DOC-1", "Bir taslak yaz")
		with self.assertRaises(NotFound):
			self.call("apply_draft", draft["draft"], user=OUTSIDER)
		self.assertEqual(self.site.saved, [])


if __name__ == "__main__":
	unittest.main()
