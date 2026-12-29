# SPDX-License-Identifier: MIT
"""Authorization checks of retry_e_documents on a site with the app installed.

These tests need a site, so the bench test runner runs them. The bench-free CC-P211 tests are
in apps/press_tr_finance/tests/test_cc_p211.py.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from press_tr_finance.api.e_document import retry_e_documents


class RetryEDocumentsAuthorizationTest(unittest.TestCase):
	def test_retry_e_documents_guest_denied(self):
		with (
			patch.object(frappe, "session", SimpleNamespace(user="Guest")),
			patch.object(frappe, "get_doc") as get_doc,
			patch("press_tr_finance.e_document.delivery.delivery") as delivery,
			self.assertRaises(frappe.PermissionError),
		):
			retry_e_documents(invoice="ACC-SINV-SAMPLE-1")
		get_doc.assert_not_called()
		delivery.assert_not_called()

	def test_retry_e_documents_without_submit_right_denied(self):
		with (
			patch.object(frappe, "session", SimpleNamespace(user="restricted@example.test")),
			patch.object(frappe, "has_permission", return_value=False),
			patch.object(frappe, "get_doc") as get_doc,
			self.assertRaises(frappe.PermissionError),
		):
			retry_e_documents()
		get_doc.assert_not_called()

	def test_retry_e_documents_foreign_data_denied(self):
		# A user without submit permission on another company's invoice cannot resend it.
		invoice = Mock()
		invoice.check_permission.side_effect = frappe.PermissionError
		with (
			patch.object(frappe, "session", SimpleNamespace(user="restricted@example.test")),
			patch.object(frappe, "has_permission", return_value=True),
			patch.object(frappe, "get_doc", return_value=invoice),
			patch("press_tr_finance.e_document.delivery.delivery") as delivery,
			self.assertRaises(frappe.PermissionError),
		):
			retry_e_documents(invoice="ACC-SINV-SAMPLE-2")
		invoice.check_permission.assert_called_once_with("submit")
		delivery.assert_not_called()
