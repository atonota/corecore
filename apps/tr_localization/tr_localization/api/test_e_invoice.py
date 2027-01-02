# SPDX-License-Identifier: MIT
"""Authorization regression checks for the e-invoice cancel endpoint; real HTTP checks remain a site gate."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from tr_localization.api.e_invoice import cancel_invoice


class EInvoiceCancelAuthorizationTest(unittest.TestCase):
    def test_cancel_invoice_guest_denied(self):
        with (
            patch.object(frappe, "session", SimpleNamespace(user="Guest")),
            patch("tr_localization.api.e_invoice.e_invoice_provider") as provider,
            self.assertRaises(frappe.PermissionError),
        ):
            cancel_invoice("ACC-SINV-2026-00011", "Order withdrawn by the buyer.")
        provider.assert_not_called()

    def test_cancel_invoice_foreign_data_denied(self):
        # The invoice exists, but record permission (with company restrictions) refuses it.
        with (
            patch.object(frappe, "session", SimpleNamespace(user="sales@other-company.test")),
            patch.object(frappe.db, "exists", return_value=True),
            patch.object(frappe, "has_permission", return_value=False) as has_permission,
            patch("tr_localization.api.e_invoice.e_invoice_provider") as provider,
            self.assertRaises(frappe.PermissionError),
        ):
            cancel_invoice("ACC-SINV-2026-00011", "Order withdrawn by the buyer.")
        has_permission.assert_called_once_with("Sales Invoice", ptype="cancel", doc="ACC-SINV-2026-00011")
        provider.assert_not_called()
