# SPDX-License-Identifier: MIT
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from press_tr_finance.delivery import retry


class RetryPermissions(unittest.TestCase):
    def test_retry_guest_denied(self):
        with (
            patch.object(frappe, "session", SimpleNamespace(user="Guest")),
            patch.object(frappe, "get_doc") as get_doc,
            self.assertRaises(frappe.PermissionError),
        ):
            retry("INV-1")
        get_doc.assert_not_called()

    def test_retry_foreign_data_denied(self):
        invoice = Mock()
        invoice.check_permission.side_effect = frappe.PermissionError
        with (
            patch.object(frappe, "session", SimpleNamespace(user="restricted@example.test")),
            patch.object(frappe, "get_doc", return_value=invoice),
            patch("press_tr_finance.delivery._delivery") as delivery,
            self.assertRaises(frappe.PermissionError),
        ):
            retry("INV-2")
        invoice.check_permission.assert_called_once_with("submit")
        delivery.assert_not_called()
